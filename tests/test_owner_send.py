"""代发 (app/proxy/owner_send.py, core/owner_send.py, cards/owner_send.py): a topic's send_as_owner draft becomes a card in
its thread, only the owner's click sends it as the owner through the 代答 sender, with the text the card's box holds,
and what came of it is kept, drawn and read by the topic's next turn."""
import dataclasses
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.cards import form_structure_problems  # noqa: E402
from support.proxy import ProxyCase, lark, user  # noqa: E402
from covey.app.proxy import owner_send as module  # noqa: E402
from covey.cards.owner_send import DROP, PICK, SEND, TEXT_FIELD  # noqa: E402
from covey.core import owner_send as records  # noqa: E402
from covey.core.jobs import upsert_job_record  # noqa: E402
from covey.feishu.transport import Failure, set_failure  # noqa: E402

TOPIC = "t" * 64
KEY = "om_job1"
ZHANG = user("ou_zs", "张三", email="zhangsan@example.com", department="算法", p2p_chat_id="oc_zs")


class DraftParseTests(unittest.TestCase):
    def test_text_recipient_and_limits(self):
        found = records.drafts({records.FIELD: [
            {"id": "a", "to": {"email": "x@example.com"}, "text": " 你好 ", "why": "通知"},
            {"id": "b", "to": "ou_x", "text": ""},
            {"id": "c", "text": "没有收件人"},
            "不是对象",
            {"id": "d", "to": "张三", "text": "x" * (records.TEXT_LIMIT + 1)},
            {"id": "e", "to": "oc_1", "text": "第四条不要"},
        ]})
        self.assertEqual([d["ref"] for d in found], ["a", "b", "c"])
        self.assertEqual((found[0]["to"], found[0]["text"], found[0]["problem"]), ({"email": "x@example.com"}, "你好", ""))
        self.assertEqual(found[1]["to"], {"open_id": "ou_x"})
        self.assertEqual(found[1]["problem"], "没有正文")
        self.assertEqual(found[2]["problem"], "没有收件人")

    def test_text_file(self):
        with self.subTest("absolute file"), mock.patch.object(Path, "read_text", return_value="AK 在这里\n"), \
                mock.patch.object(Path, "is_file", return_value=True), \
                mock.patch.object(Path, "stat", return_value=SimpleNamespace(st_size=10)):
            found = records.drafts({records.FIELD: [{"to": {"name": "张三"}, "text_file": "/abs/msg.txt"}]})
            self.assertEqual((found[0]["text"], found[0]["problem"]), ("AK 在这里", ""))
        found = records.drafts({records.FIELD: [{"to": {"name": "张三"}, "text_file": "rel/msg.txt"}]})
        self.assertIn("绝对路径", found[0]["problem"])

    def test_transitions(self):
        self.assertEqual(records.TRANSITIONS["uncertain"], ())
        self.assertNotIn("sending", records.TRANSITIONS["sent"])
        # A draft certainly not sent gives way to a newer one like a draft never tried (T825).
        self.assertIn("superseded", records.TRANSITIONS["unsent"])

    def test_a_withdrawal_is_no_draft_and_takes_no_room_of_the_drafts(self):
        checkpoint = {records.FIELD: [{"id": "old", "withdraw": True}, {"id": "old", "withdraw": True},
                                      {"id": "x", "withdraw": "yes", "to": "ou_x", "text": "不是撤回"},
                                      {"withdraw": True}, *({"id": str(n), "to": "ou_x", "text": "hi"} for n in range(3))]}
        self.assertEqual(records.withdrawals(checkpoint), ["old"])
        self.assertEqual([d["ref"] for d in records.drafts(checkpoint)], ["x", "0", "1"])
        self.assertEqual(records.withdrawals({records.FIELD: "x"}), [])

    def test_who_a_draft_goes_to(self):
        drafted = {"to": {"email": "ZhangSan@example.com"}, "recipient": {"open_id": "ou_zs", "chat_id": "oc_zs", "name": "张三"}}
        self.assertEqual(records.recipient_keys(drafted), {"email:zhangsan@example.com", "open_id:ou_zs", "chat_id:oc_zs"})
        self.assertEqual(records.recipient_keys({"to": {"name": "张三"}}), {"name:张三"})
        self.assertEqual(records.recipient_keys({"to": {"group": "研发群"}}), {"group:研发群"})
        self.assertEqual(records.recipient_keys({"to": {"chat_name": "项目群"}}), {"group:项目群"})
        self.assertEqual(records.recipient_keys({"recipient": {"user_id": "71001", "name": "新人"}}), {"user_id:71001"})
        self.assertEqual(records.recipient_keys({}), set())

    def test_group_and_chat_name_targets(self):
        found = records.drafts({records.FIELD: [
            {"id": "g1", "to": {"group": " 研发群 "}, "text": "发版了", "why": "同步"},
            {"id": "g2", "to": {"chat_name": "项目群"}, "text": "开会", "why": "提醒"},
        ]})
        self.assertEqual(found[0]["to"], {"group": "研发群"})
        self.assertEqual(found[1]["to"], {"chat_name": "项目群"})
        self.assertEqual(records.target_group(found[0]["to"]), "研发群")
        self.assertEqual(records.target_group(found[1]["to"]), "项目群")


def walk(node):
    """Every dict of a card, depth first."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


class OwnerSendCase(ProxyCase):
    def setUp(self):
        super().setUp()
        self.owner = self.proxy.owner_send
        self.app.messenger.send_message = mock.Mock(return_value="om_line")
        self.jctx = dataclasses.replace(self.ctx, topic_id=TOPIC, reply_to_message_id="om_thread")
        self.enterContext(mock.patch.object(module, "context_for_job", return_value=self.jctx))
        self.enterContext(mock.patch.object(module, "topic_label", return_value="T9「通知」"))
        self.enterContext(mock.patch("covey.app.topic_links.topic_thread_link", return_value=("", "")))
        self.cp = Path(self.root) / "cp.json"
        self.job = SimpleNamespace(message_id=KEY, job_id=9, topic_id=TOPIC, chat_id="oc_owner")
        self.lark.send.return_value = ("om_draft", False)

    def finished(self, drafts, key=KEY, **fields):
        self.cp.write_text(json.dumps({records.FIELD: drafts}, ensure_ascii=False))
        upsert_job_record(self.state, key, **{"status": "done", "verified_reply_authorized": True, "job_id": 9,
                                              "topic_id": TOPIC, "chat_id": "oc_owner", "checkpoint_path": str(self.cp),
                                              **fields})

    def draft(self, to=None, people=(ZHANG,)):
        self.finished([{"id": "zs", "to": to or {"email": "zhangsan@example.com"}, "text": "AK 开好了", "why": "交付"}])
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark(list(people))):
            self.owner.collect(self.job, self.ctx)
        return records.read(self.state, records.record_id(KEY, "zs"))

    def click(self, record, kind, *, owner=True, box=None, **more):
        value = {"kind": kind, "draft": record["id"], **more}
        event = {"message_id": record["message_id"], "operator_id": "ou_me", "action_value": value,
                 **({"form_value": {TEXT_FIELD: box}} if box is not None else {})}
        return self.owner.click(self.ctx, event, value, owner)


class CollectTests(OwnerSendCase):
    def test_card_in_the_topic_thread_and_a_top_line(self):
        record = self.draft()
        self.assertEqual(record["status"], "drafted")
        self.assertEqual(record["recipient"]["open_id"], "ou_zs")
        self.assertEqual(record["recipient"]["chat_id"], "oc_zs")
        self.assertEqual(record["message_id"], "om_draft")
        self.assertEqual(self.lark.send.call_args.kwargs.get("reply_to_message_id")
                         or self.lark.send.call_args.args[-1], "om_thread")
        top = self.app.messenger.send_message.call_args
        self.assertIn("等你确认", top.args[2])
        self.assertFalse(top.kwargs.get("reply_to_message_id"))

    def test_group_topic_draft_skips_top_level_notice(self):
        from covey.core import groups

        team = "oc_team_group"
        groups.save_group(self.state, team, lambda rec: {**rec, "active": True, "external": False})
        self.finished([{"id": "zs", "to": {"email": "zhangsan@example.com"}, "text": "AK 开好了", "why": "交付"}],
                      key="om_grp_job", chat_id=team)
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_grp_job", job_id=9, topic_id=TOPIC, chat_id=team), self.ctx)
        record = records.read(self.state, records.record_id("om_grp_job", "zs"))
        self.assertEqual(record["status"], "drafted")
        self.assertEqual(record["message_id"], "om_draft")
        self.assertNotIn("top_message_id", record)
        self.app.messenger.send_message.assert_not_called()

    def test_read_twice_drafts_once(self):
        self.draft()
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(self.job, self.ctx)
        self.assertEqual(self.lark.send.call_count, 1)

    def test_not_authorized_or_not_finished_is_ignored(self):
        for key, fields in (("om_a", {"verified_reply_authorized": False}), ("om_b", {"status": "failed"})):
            with self.subTest(fields):
                self.finished([{"to": "x@example.com", "text": "hi"}], key=key, **fields)
                self.owner.collect(SimpleNamespace(message_id=key, job_id=9, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
                self.assertEqual(records.topic_records(self.state, TOPIC), [])

    def test_several_people_of_a_name_are_offered(self):
        other = user("ou_zs2", "张三", email="zhangsan2@example.com", department="生活服务")
        record = self.draft(to={"name": "张三"}, people=(ZHANG, other))
        self.assertEqual(record["view"]["state"], "choose")
        self.assertEqual(len(record["candidates"]), 2)
        self.assertEqual(self.click(record, PICK, pick=1), "owner_send_pick")
        record = records.read(self.state, record["id"])
        self.assertEqual(record["recipient"]["open_id"], "ou_zs2")
        self.assertEqual(record["view"]["state"], "drafted")

    def test_nobody_found(self):
        record = self.draft(people=())
        self.assertEqual(record["status"], "declined")
        self.assertEqual(record["view"]["state"], "unresolved")
        self.assertIn("没查到", record["reason"])
        top = self.app.messenger.send_message.call_args
        self.assertIn("没找到收件人", top.args[2])
        self.assertIn("没找到收件人", json.dumps(top.kwargs["card"], ensure_ascii=False))
        self.assertFalse(top.kwargs.get("reply_to_message_id"))

    def test_off_without_sender(self):
        self.finished([{"to": "x@example.com", "text": "hi"}])
        with mock.patch.object(module, "available", return_value=False):
            self.owner.collect(self.job, self.ctx)
            self.assertEqual(module.turn_note(self.jctx, self.job), "")
        self.assertEqual(records.topic_records(self.state, TOPIC), [])
        self.assertEqual(self.app.messenger.send_message.call_args.args[2], module.OFF)


class ClickTests(OwnerSendCase):
    def sent_with(self, result):
        web_send = mock.Mock(return_value=result)
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        return web_send

    def test_only_the_owner_sends(self):
        web_send = self.sent_with({"ok": True, "submitted": True, "message_id": "om_x"})
        record = self.draft()
        self.assertEqual(self.click(record, SEND, owner=False, box="hi"), "owner_only")
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")
        web_send.assert_not_called()

    def test_send_the_edited_text(self):
        web_send = self.sent_with({"ok": True, "submitted": True, "message_id": "om_x"})
        record = self.draft()
        self.assertEqual(self.click(record, SEND, box=" AK 开好了，改过 ", text=records.digest("AK 开好了")), "owner_send")
        _, _, contact, batch, text = web_send.call_args.args
        self.assertEqual(text, "AK 开好了，改过")
        self.assertEqual((contact["target"], contact["chat_id"], batch["id"]), ("ou_zs", "oc_zs", record["id"]))
        self.assertFalse(self.proxy.web_lock.locked())
        record = records.read(self.state, record["id"])
        self.assertEqual((record["status"], record["message_id"], record["edited"]), ("sent", "om_x", True))
        self.assertIn("已以你的身份发给张三", self.app.messenger.send_message.call_args.args[2])
        lines = records.turn_lines(self.state, TOPIC)
        self.assertIn("已发出", lines[0])
        self.assertIn("用户改过正文", lines[0])
        # The outcome reaches the topic's next turn; the rule itself only with words that may send (WAVE12 C9).
        note = module.turn_note(self.jctx, self.job)
        self.assertIn("之前的代发草稿：\n" + lines[0], note)
        self.assertNotIn(records.RULE, note)
        asking = SimpleNamespace(**{**vars(self.job), "user_text": "再通知一下李四"})
        self.assertIn(records.RULE, module.turn_note(self.jctx, asking))

    def test_a_draft_with_a_blank_left_is_not_sent_until_the_box_is_filled(self):
        # T604 #41: the topic's text and the owner's edit are both checked; the card stays open and says what is left.
        web_send = self.sent_with({"ok": True, "submitted": True, "message_id": "om_x"})
        self.finished([{"id": "zs", "to": {"email": "zhangsan@example.com"}, "text": "会议改到【日期】，请确认", "why": "交付"}])
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(self.job, self.ctx)
        record = records.read(self.state, records.record_id(KEY, "zs"))
        self.assertIn("没填的占位符", json.dumps(module.owner_send_card(record, {"state": "drafted"}), ensure_ascii=False))
        for box in ("会议改到【日期】，请确认", "会议改到 {{date}}", "会议改到 TODO", "会议改到 xx月xx日"):
            self.assertEqual(self.click(record, SEND, box=box, text=records.digest(record["text"])), "owner_send_refused", box)
        web_send.assert_not_called()
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")
        self.assertEqual(self.click(record, SEND, box="会议改到周五下午三点", text=records.digest(record["text"])), "owner_send")
        self.assertEqual(web_send.call_args.args[-1], "会议改到周五下午三点")

    def test_changed_card_is_refused(self):
        web_send = self.sent_with({"ok": True, "submitted": True})
        record = self.draft()
        self.assertEqual(self.click(record, SEND, box="hi", text="000000000000"), "owner_send_stale")
        web_send.assert_not_called()

    def test_value_text_digest_kept_apart_from_form(self):
        # The button's value names the digest under "text"; the form's box is form_value["text"].
        self.sent_with({"ok": True, "submitted": True, "message_id": "om_x"})
        record = self.draft()
        self.assertEqual(self.click(record, SEND, box="", text=records.digest("AK 开好了")), "owner_send_refused")
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")

    def test_not_sent_then_sent_again(self):
        web_send = self.sent_with({"ok": False, "submitted": False, "type": "auth", "error": "登录已失效"})
        record = self.draft()
        with mock.patch.object(self.proxy.web_login, "login_gone") as gone:
            self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了"))
        gone.assert_called_once()
        record = records.read(self.state, record["id"])
        self.assertEqual((record["status"], record["reason"]), ("unsent", "登录已失效"))
        self.assertEqual(record["view"]["state"], "unsent")
        # The sender's reason as it is, and the way on, whatever the cause (T825: not only the text can be at fault).
        self.assertEqual(self.app.messenger.send_message.call_args.args[2],
                         "⚠️ 代发给张三的消息没发出：登录已失效。处理好后在卡上点“重新发送”（要改正文就先在框里改）。")
        web_send.return_value = {"ok": True, "submitted": True, "message_id": "om_y"}
        self.assertEqual(self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了")), "owner_send")
        self.assertEqual(records.read(self.state, record["id"])["status"], "sent")
        self.assertEqual(web_send.call_count, 2)

    def test_maybe_sent_is_never_sent_again(self):
        web_send = self.sent_with({"ok": False, "submitted": True, "type": "timeout", "error": "300 秒没有结果"})
        record = self.draft()
        with mock.patch.object(self.proxy.web, "read_back", return_value={}):
            self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了"))
        record = records.read(self.state, record["id"])
        self.assertEqual(record["status"], "uncertain")
        self.assertEqual(self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了")), "owner_send_stale")
        self.assertEqual(web_send.call_count, 1)

    def test_drop_asks_in_place_first_and_only_the_confirmation_drops(self):
        # U38: 不发送 turns its row into a question with 确认不发 (red border, not the main button) and 取消; nothing is dropped yet.
        record = self.draft()
        self.assertEqual(self.click(record, DROP), "owner_send_drop_ask")
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")
        shown = records.read(self.state, record["id"])["view"]
        self.assertTrue(shown["confirm"])
        card = module.owner_send_card(records.read(self.state, record["id"]), shown)
        self.assertEqual(form_structure_problems(card), [])
        self.assertFalse([e for e in walk(card) if e.get("tag") in ("form", "input")])
        self.assertIn("AK 开好了", json.dumps(card, ensure_ascii=False))
        buttons = {e["text"]["content"]: e for e in walk(card) if e.get("tag") == "button"}
        self.assertEqual(sorted(buttons), ["取消", "确认不发"])  # 发送 and 先问一句 are gone with the row.
        self.assertEqual(buttons["确认不发"]["type"], "danger")
        self.assertNotEqual(buttons["确认不发"]["type"], "primary_filled")
        self.assertFalse([e for e in walk(card) if "confirm" in e and e.get("tag") == "button"])  # No Feishu confirm popup.
        self.assertEqual(self.click(record, DROP, confirm=True), "owner_send_drop")
        self.assertEqual(records.read(self.state, record["id"])["status"], "declined")

    def test_cancel_draws_the_card_back_as_it_was(self):
        record = self.draft()
        self.click(record, DROP)
        self.assertEqual(self.click(record, DROP, cancel=True), "owner_send_keep")
        again = records.read(self.state, record["id"])
        self.assertEqual(again["status"], "drafted")
        self.assertFalse(again["view"].get("confirm"))
        rebuilt = module.owner_send_card(again, again["view"])
        self.assertEqual(form_structure_problems(rebuilt), [])
        labels = [e["text"]["content"] for e in walk(rebuilt) if e.get("tag") == "button"]
        self.assertEqual(labels, ["发送", "不发送", "先问一句"])
        self.assertEqual(self.click(record, DROP, confirm=True), "owner_send_drop_ask")  # Nothing asked now: asks again.
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")

    def test_drop_confirm_card_masks_sensitive_data_and_respects_hide(self):
        from covey.cards.owner_send import owner_send_card
        base = {"id": "0" * 32, "status": "drafted", "text": "找 a@example.com 或 13812345678",
                "recipient": {"name": "张三", "email": "zhangsan@example.com"}}
        confirm = owner_send_card(base, {"state": "drafted", "confirm": True})
        self.assertEqual(form_structure_problems(confirm), [])
        self.assertFalse([e for e in walk(confirm) if e.get("tag") in ("form", "input")])
        rendered = json.dumps(confirm, ensure_ascii=False)
        self.assertNotIn("@example.com", rendered)
        self.assertNotIn("13812345678", rendered)
        self.assertIn("a@…", rendered)
        self.assertIn("138&#42;&#42;&#42;&#42;5678", rendered)
        hidden = owner_send_card(base, {"state": "drafted", "confirm": True, "hide": True})
        self.assertEqual(form_structure_problems(hidden), [])
        self.assertNotIn("138&#42;&#42;&#42;&#42;5678", json.dumps(hidden, ensure_ascii=False))
        self.assertIn("内容审核拦下", json.dumps(hidden, ensure_ascii=False))

    def test_failed_card_update_on_drop_tells_under_card_once_instead_of_silently_ignoring(self):
        record = self.draft()
        self.app.messenger.send_message.reset_mock()
        err = Failure("api_rejected", code="300123", detail="ErrMsg: there is no submit button in the form container")

        def reject(*args, **kwargs):
            set_failure(err)
            return None

        self.lark.api.side_effect = reject
        self.assertEqual(self.click(record, DROP), "owner_send_drop_ask")
        # Record view was not updated on disk because CardKit rejected the write.
        self.assertFalse(records.read(self.state, record["id"])["view"].get("confirm"))
        self.assertEqual(self.app.messenger.send_message.call_count, 1)
        call = self.app.messenger.send_message.call_args
        self.assertEqual(call.args[1], "oc_owner")
        self.assertEqual(call.kwargs.get("reply_to_message_id"), "om_draft")
        self.assertIn("代发草稿卡没更新", call.args[2])
        self.assertIn("300123", call.args[2])
        # Repeated clicks on the same broken card do not spam duplicate error lines.
        self.assertEqual(self.click(record, DROP), "owner_send_drop_ask")
        self.assertEqual(self.app.messenger.send_message.call_count, 1)

    def test_failed_card_update_on_confirm_drop_reports_draft_is_already_declined(self):
        record = self.draft()
        self.assertEqual(self.click(record, DROP), "owner_send_drop_ask")
        self.app.messenger.send_message.reset_mock()
        err = Failure("api_rejected", code="230031", detail="message expired")

        def reject(*args, **kwargs):
            set_failure(err)
            return None

        self.lark.api.side_effect = reject
        self.assertEqual(self.click(record, DROP, confirm=True), "owner_send_drop")
        self.assertEqual(records.read(self.state, record["id"])["status"], "declined")
        self.assertEqual(self.app.messenger.send_message.call_count, 1)
        call = self.app.messenger.send_message.call_args
        self.assertEqual(call.kwargs.get("reply_to_message_id"), "om_draft")
        self.assertIn("230031", call.args[2])
        self.assertIn("草稿已作废", call.args[2])

    def test_failed_card_update_after_send_replies_under_draft_card_not_recipient_message(self):
        self.sent_with({"ok": True, "submitted": True, "message_id": "om_recipient_msg"})
        record = self.draft()
        self.app.messenger.send_message.reset_mock()
        # First PUT (state=sending) succeeds; second PUT (state=sent) fails.
        err = Failure("network_timeout", retryable=True, ambiguous=True)
        outcomes = [{"code": 0}, None]

        def put_effect(*args, **kwargs):
            ans = outcomes.pop(0) if outcomes else {"code": 0}
            if ans is None:
                set_failure(err)
            return ans

        self.lark.api.side_effect = put_effect
        self.assertEqual(self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了")), "owner_send")
        self.assertEqual(records.read(self.state, record["id"])["status"], "sent")
        not_updated = [c for c in self.app.messenger.send_message.call_args_list if "代发草稿卡" in c.args[2]]
        self.assertEqual(len(not_updated), 1)
        self.assertEqual(not_updated[0].kwargs.get("reply_to_message_id"), "om_draft")
        self.assertIn("可能没更新", not_updated[0].args[2])

    def test_the_sensitive_cards_cannot_be_forwarded_and_others_are_as_they_were(self):
        record = self.draft()
        self.assertIs(module.owner_send_card(record, {"state": "drafted"})["config"]["enable_forward"], False)
        from covey.cards.elements import card
        self.assertNotIn("enable_forward", card([], "x").get("config", {}))

    def test_drop(self):
        web_send = self.sent_with({"ok": True, "submitted": True})
        record = self.draft()
        self.click(record, DROP)
        self.assertEqual(self.click(record, DROP, confirm=True), "owner_send_drop")
        self.assertEqual(records.read(self.state, record["id"])["status"], "declined")
        web_send.assert_not_called()
        self.assertIn("没发（用户点了不发）", records.turn_lines(self.state, TOPIC)[0])

    def test_busy_tool_is_not_sent(self):
        web_send = self.sent_with({"ok": True, "submitted": True})
        record = self.draft()
        self.proxy.web_lock.acquire()
        try:
            with mock.patch.object(module, "WEB_WAIT", 0.01):
                self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了"))
        finally:
            self.proxy.web_lock.release()
        web_send.assert_not_called()
        self.assertEqual(records.read(self.state, record["id"])["status"], "unsent")


class CardTests(unittest.TestCase):
    def test_masked_and_read_only(self):
        from covey.cards.owner_send import EDIT_LIMIT, editable, masked, owner_send_card
        self.assertEqual(masked("找 zhangsan.zs@example.com 或 13812345678"), "找 zhangsan.zs@… 或 138****5678")
        self.assertTrue(editable("短的正文"))
        self.assertFalse(editable("x" * (EDIT_LIMIT + 1)))
        self.assertFalse(editable("邮箱 a@example.com"))
        record = {"id": "0" * 32, "status": "drafted", "text": "邮箱 a@example.com",
                  "recipient": {"name": "张三", "email": "zhangsan.zs@example.com"}}
        card = json.dumps(owner_send_card(record, {"state": "drafted"}), ensure_ascii=False)
        self.assertNotIn("@example.com", card)
        # No box for the text (it would send the mask); only 先问一句's line, which sends no text (T604).
        self.assertNotIn('"name": "text"', card)
        self.assertEqual(card.count('"tag": "input"'), 1)
        self.assertIn('"name": "ask"', card)
        hidden = json.dumps(owner_send_card({**record, "text": "正文"}, {"state": "drafted", "hide": True}), ensure_ascii=False)
        self.assertNotIn("正文\"", hidden.replace("正文飞书", ""))


class PlaceholderTests(unittest.TestCase):
    def test_what_counts_as_an_unfilled_blank(self):
        for text in ("发给【姓名】", "{{name}} 你好", "密码是 ${PASSWORD}", "TODO 补上", "待填", "xx月xx日开会", "<此处填写>", "[待补充]"):
            self.assertTrue(records.placeholders(text), text)
        for text in ("会议改到周五下午三点", "用 todo 列表跟进", "价格 100元", "x 轴", "xx"):
            self.assertEqual(records.placeholders(text), [], text)
        self.assertEqual(records.placeholders("【a】和【a】和{{b}}"), ["【a】", "{{b}}"])


class ReadOnlyTests(OwnerSendCase):
    def test_a_read_only_text_goes_as_the_topic_wrote_it(self):
        web_send = mock.Mock(return_value={"ok": True, "submitted": True, "message_id": "om_x"})
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        text = "联系 a@example.com\n" + "x" * 1200
        self.finished([{"id": "zs", "to": {"email": "zhangsan@example.com"}, "text": text}])
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(self.job, self.ctx)
        record = records.read(self.state, records.record_id(KEY, "zs"))
        self.assertEqual(self.click(record, SEND, box="被改的", text=records.digest(text)), "owner_send")
        self.assertEqual(web_send.call_args.args[-1], text)

    def test_card_refused_is_sent_again_without_the_text(self):
        self.lark.api.side_effect = [None, {"code": 0, "data": {"card_id": "rcid"}}]
        record = self.draft()
        self.assertTrue(record["view"].get("hide"))
        self.assertEqual(record["message_id"], "om_draft")


class TurnNoteTests(OwnerSendCase):
    def test_old_outcomes_are_left_out(self):
        records.write(self.state, {"id": "a" * 32, "ref": "old", "topic_id": TOPIC, "status": "sent", "created_at": 1,
                                   "ended_at": time.time() - 2 * 24 * 3600, "to_label": "张三", "history": []})
        self.assertEqual(records.turn_lines(self.state, TOPIC), [])

    def test_the_drafts_still_waiting_are_told_whatever_their_age(self):
        # T807 (T825): a turn said it had taken two drafts back while their cards still waited; it was never told of them.
        old = time.time() - 3 * 24 * 3600
        for n, (status, reason) in enumerate((("drafted", ""), ("unsent", "发送工具调用 lark-cli 失败"), ("sending", ""),
                                              ("declined", "用户点了不发"), ("superseded", ""))):
            records.write(self.state, {"id": str(n) * 32, "ref": f"d{n}", "topic_id": TOPIC, "status": status,
                                       "reason": reason, "created_at": old + n, "to_label": "张三", "history": []})
        waiting = records.open_lines(self.state, TOPIC)
        self.assertEqual([line.split("（")[0] for line in waiting], ["- 草稿 d2", "- 草稿 d1", "- 草稿 d0"])
        self.assertIn("上次没发出（发送工具调用 lark-cli 失败），卡上可以重新发送", waiting[1])
        self.assertIn("卡还开着，等用户确认", waiting[2])
        note = module.turn_note(self.jctx, self.job)
        self.assertIn(records.OPEN_HEAD + "\n" + "\n".join(waiting), note)
        self.assertIn("不要再起一张一样的", note)
        self.assertIn('"withdraw":true', note)

    def test_the_earlier_checkpoint_shown_leaves_out_the_drafts_taken_in(self):
        records.write(self.state, {"id": "a" * 32, "ref": "taken", "topic_id": TOPIC, "status": "drafted", "created_at": 1,
                                   "history": []})
        entries = [{"id": "taken", "to": "ou_x", "text": "收下了"}, {"id": "lost", "to": "ou_x", "text": "那一轮失败了"}]
        prior = {"phase": "等用户", records.FIELD: entries}
        self.assertEqual(module.untaken(self.jctx, self.job, prior), {"phase": "等用户", records.FIELD: entries[1:]})
        nested = {"status": "failed", "checkpoint": {"phase": "x", records.FIELD: entries[:1]}}
        self.assertEqual(module.untaken(self.jctx, self.job, nested), {"status": "failed", "checkpoint": {"phase": "x"}})
        for same in (None, {"subagents": {}}, {"phase": "x"}, {records.FIELD: entries[1:]}):
            self.assertIs(module.untaken(self.jctx, self.job, same), same)


class PileUpTests(OwnerSendCase):
    """T825: a topic the owner goes on asking does not pile up 代发 cards (T807 had five, two to each of two people,
    after the turn in between said it had taken two back)."""

    LISI = user("ou_ls", "李四", email="lisi@example.com", department="运营")
    WANGWU = user("ou_ww", "王五", email="wangwu@example.com", department="平台")
    ZHAOLIU = user("ou_zl", "赵六", email="zhaoliu@example.com", department="容量")

    def turn(self, key, drafts):
        self.finished(drafts, key=key)
        people = {p["email"]: [p] for p in (self.LISI, self.WANGWU, self.ZHAOLIU)}
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark(people)):
            self.owner.collect(SimpleNamespace(message_id=key, job_id=9, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)

    def waiting(self):
        return sorted(r["ref"] for r in records.topic_records(self.state, TOPIC) if r["status"] in ("drafted", "unsent"))

    def test_the_turns_of_t807_leave_the_owner_two_cards_not_five(self):
        self.turn("om_7278", [{"id": "p0-lisi", "to": {"email": "lisi@example.com"}, "text": "P0 合约"},
                              {"id": "uce-zhaoliu", "to": {"email": "zhaoliu@example.com"}, "text": "UCE 配额"}])
        self.turn("om_7292", [{"id": "950pr-wangwu", "to": {"email": "wangwu@example.com"}, "text": "950PR 适配"},
                              {"id": "950pr-lisi", "to": {"email": "lisi@example.com"}, "text": "950PR 运营"}])
        # A newer draft to 李四 took the place of the older one still on its card, its card redrawn as replaced.
        self.assertEqual(self.waiting(), ["950pr-lisi", "950pr-wangwu", "uce-zhaoliu"])
        older = records.read(self.state, records.record_id("om_7278", "p0-lisi"))
        self.assertEqual((older["status"], older["view"]["state"]), ("superseded", "superseded"))
        self.assertEqual(older["superseded_by"], records.record_id("om_7292", "950pr-lisi"))
        self.turn("om_7328", [{"id": "950pr-wangwu", "withdraw": True}, {"id": "950pr-lisi", "withdraw": True}])
        self.assertEqual(self.waiting(), ["uce-zhaoliu"])
        taken = records.read(self.state, records.record_id("om_7292", "950pr-wangwu"))
        self.assertEqual((taken["status"], taken["reason"], taken["view"]["notice"]),
                         ("declined", module.WITHDRAWN, module.WITHDRAWN_NOTICE))
        self.assertIn("没发（话题撤回了这条草稿）", "\n".join(records.turn_lines(self.state, TOPIC)))
        self.turn("om_7332", [{"id": "950pr-wangwu-short", "to": {"email": "wangwu@example.com"}, "text": "短的"}])
        self.assertEqual(self.waiting(), ["950pr-wangwu-short", "uce-zhaoliu"])

    def test_a_turn_that_writes_two_to_one_person_or_one_again_keeps_them(self):
        self.turn("om_a", [{"id": "one", "to": {"email": "wangwu@example.com"}, "text": "第一件事"}])
        self.turn("om_b", [{"id": "one", "to": {"email": "wangwu@example.com"}, "text": "第一件事"},
                           {"id": "two", "to": {"email": "wangwu@example.com"}, "text": "第二件事"},
                           {"id": "three", "to": {"email": "wangwu@example.com"}, "text": "第三件事"}])
        # ``one`` copied as it was: its card stays, no second; two and three, of the same turn, both stay.
        self.assertEqual(self.waiting(), ["one", "three", "two"])
        self.assertEqual(records.read(self.state, records.record_id("om_b", "one")), {})
        self.assertEqual(self.lark.send.call_count, 3)

    def test_a_copy_of_a_sent_draft_is_not_offered_again_and_one_the_owner_dropped_is(self):
        self.turn("om_a", [{"id": "note", "to": {"email": "wangwu@example.com"}, "text": "通知"},
                           {"id": "ask", "to": {"email": "lisi@example.com"}, "text": "问一下"}])
        first = records.read(self.state, records.record_id("om_a", "note"))
        records.move(self.state, records.move(self.state, first, "sending"), "sent")
        dropped = records.read(self.state, records.record_id("om_a", "ask"))
        records.move(self.state, dropped, "declined", reason="用户点了不发")
        self.turn("om_b", [{"id": "note", "to": {"email": "wangwu@example.com"}, "text": "通知"},
                           {"id": "ask", "to": {"email": "lisi@example.com"}, "text": "问一下"}])
        self.assertEqual(records.read(self.state, records.record_id("om_b", "note")), {})
        self.assertEqual(records.read(self.state, records.record_id("om_b", "ask"))["status"], "drafted")
        self.assertTrue(any("owner send repeated" in line and "status=sent" in line for line in self.logs))

    def test_a_draft_not_sent_gives_way_and_a_withdrawal_of_nothing_waiting_does_nothing(self):
        self.turn("om_a", [{"id": "note", "to": {"email": "wangwu@example.com"}, "text": "通知"}])
        record = records.read(self.state, records.record_id("om_a", "note"))
        records.move(self.state, records.move(self.state, record, "sending"), "unsent", reason="发送失败")
        self.turn("om_b", [{"id": "note", "to": {"email": "wangwu@example.com"}, "text": "通知，改过"}])
        self.assertEqual(records.read(self.state, record["id"])["status"], "superseded")
        sent_cards = self.lark.send.call_count
        self.turn("om_c", [{"id": "gone", "withdraw": True}])
        self.assertEqual((self.waiting(), self.lark.send.call_count), (["note"], sent_cards))
        # No recipient found for the newer one: the older to the same e-mail stays.
        self.finished([{"id": "nobody", "to": {"email": "wangwu@example.com"}, "text": "再说一次"}], key="om_d")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([])):
            self.owner.collect(SimpleNamespace(message_id="om_d", job_id=9, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        self.assertEqual(self.waiting(), ["note"])


class TopRefreshTests(OwnerSendCase):
    """The top-level notice card tracks settled draft outcomes in place via patch_card, skips transient sending, and
    leaves legacy records without top_message_id untouched."""

    def setUp(self):
        super().setUp()
        self.app.messenger.patch_card = mock.Mock(return_value=True)

    def patched_cards(self):
        return [(call.args[1], json.dumps(call.args[2], ensure_ascii=False))
                for call in self.app.messenger.patch_card.call_args_list]

    def test_top_card_refreshes_on_settled_states_and_skips_sending(self):
        web_send = mock.Mock(return_value={"ok": True, "submitted": True, "message_id": "om_x"})
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        record = self.draft()
        self.assertEqual(record["top_message_id"], "om_line")
        self.assertEqual(self.click(record, SEND, box="AK 开好了", text=records.digest("AK 开好了")), "owner_send")
        patches = self.patched_cards()
        # Only settled "sent" is patched; transient "sending" is skipped so late writes cannot clobber settled state.
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0][0], "om_line")
        self.assertIn("已发出", patches[0][1])
        self.assertNotIn("发送中", patches[0][1])

    def test_top_card_refreshes_on_drop_unsent_uncertain_and_supersede(self):
        # Drop -> declined.
        record = self.draft()
        self.click(record, DROP)
        self.app.messenger.patch_card.assert_not_called()
        self.assertEqual(self.click(record, DROP, confirm=True), "owner_send_drop")
        self.assertIn("不发了", self.patched_cards()[-1][1])

        # Unsent -> red tag; then uncertain -> no resend tag.
        web_send = mock.Mock(return_value={"ok": False, "submitted": False, "type": "auth", "error": "登录已失效"})
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        self.finished([{"id": "d2", "to": {"email": "zhangsan@example.com"}, "text": "第二条"}], key="om_j2")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_j2", job_id=10, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec2 = records.read(self.state, records.record_id("om_j2", "d2"))
        self.assertEqual(rec2["top_message_id"], "om_line")
        with mock.patch.object(self.proxy.web_login, "login_gone"):
            self.click(rec2, SEND, box="第二条", text=records.digest("第二条"))
        self.assertIn("没发出", self.patched_cards()[-1][1])

        web_send.return_value = {"ok": False, "submitted": True, "type": "timeout", "error": "超时"}
        with mock.patch.object(self.proxy.web, "read_back", return_value={}):
            self.click(records.read(self.state, rec2["id"]), SEND, box="第二条", text=records.digest("第二条"))
        self.assertIn("没能确认", self.patched_cards()[-1][1])

        # Supersede and legacy record without top_message_id.
        self.finished([{"id": "d3", "to": {"email": "zhangsan@example.com"}, "text": "旧版"}], key="om_j3")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_j3", job_id=11, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec3 = records.read(self.state, records.record_id("om_j3", "d3"))
        self.finished([{"id": "d3", "to": {"email": "zhangsan@example.com"}, "text": "新版"}], key="om_j4")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_j4", job_id=12, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        self.assertIn("已替换", self.patched_cards()[-1][1])
        self.assertEqual(records.read(self.state, rec3["id"])["status"], "superseded")

        # Legacy record without top_message_id skips patch_card cleanly.
        before = self.app.messenger.patch_card.call_count
        self.owner.refresh_top(self.ctx, {"id": "0" * 32, "topic_id": TOPIC}, "declined")
        self.assertEqual(self.app.messenger.patch_card.call_count, before)


class WebActTests(OwnerSendCase):
    """Web workbench actions (data contract v79): send/drop/pick/ask share the record lock and guards with Feishu."""

    def setUp(self):
        super().setUp()
        self.app.messenger.patch_card = mock.Mock(return_value=True)
        self.changed: list[str] = []
        self.owner.on_change = self.changed.append
        self.spawned: list[threading.Thread] = []
        orig_thread = threading.Thread

        def track_thread(*args, **kwargs):
            t = orig_thread(*args, **kwargs)
            self.spawned.append(t)
            return t

        self.enterContext(mock.patch.object(module.threading, "Thread", side_effect=track_thread))

    def join_sends(self):
        for thread in list(self.spawned):
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

    def test_send_with_edited_text_updates_feishu_cards_and_notifies_websync(self):
        web_send = mock.Mock(return_value={"ok": True, "submitted": True, "message_id": "om_sent_web"})
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        record = self.draft()
        self.assertEqual(self.changed, [TOPIC])  # Created draft notifies WebSync once.
        self.changed.clear()

        ok, msg = self.owner.web_act(
            self.jctx,
            record["id"],
            "send",
            {"digest": records.digest(record["text"]), "text": "AK 已更新，请查收\n第二行"},
            owner=True,
            operator_id="ou_me",
            op_id="op-send-1",
            chat_id="oc_owner",
        )
        self.assertTrue(ok, msg)
        self.assertIn("张三", msg)
        self.join_sends()

        final = records.read(self.state, record["id"])
        self.assertEqual(final["status"], "sent")
        self.assertEqual(final["text"], "AK 已更新，请查收\n第二行")
        self.assertTrue(final["edited"])
        self.assertEqual(web_send.call_count, 1)
        self.assertEqual(web_send.call_args.args[4], "AK 已更新，请查收\n第二行")
        # Both sending start and send completion notify WebSync.
        self.assertEqual(self.changed, [TOPIC, TOPIC])
        # Feishu draft card was updated (PUT) for sending + sent, and top card patched for settled sent.
        put_calls = [c for c in self.lark.api.call_args_list if "PUT" in c.args]
        self.assertGreaterEqual(len(put_calls), 2)
        patched = json.dumps(self.app.messenger.patch_card.call_args.args[2], ensure_ascii=False)
        self.assertIn("已发出", patched)

    def test_send_guards_reject_non_owner_bad_digest_placeholders_too_long_and_uncertain(self):
        record = self.draft()
        digest = records.digest(record["text"])
        cases = [
            ("non-owner", {"digest": digest}, {"owner": False}, "仅机器人的使用者"),
            ("wrong-topic", {"digest": digest}, {"ctx": dataclasses.replace(self.jctx, topic_id="x" * 64)}, "不属于当前话题"),
            ("wrong-chat", {"digest": digest}, {"chat_id": "oc_other"}, "不在当前会话"),
            ("bad-digest", {"digest": "0" * 12}, {}, "刚更新过"),
            ("empty-text", {"digest": digest, "text": "   "}, {}, "正文是空的"),
            ("too-long", {"digest": digest, "text": "字" * (records.TEXT_LIMIT + 1)}, {}, f"超过 {records.TEXT_LIMIT} 字"),
            ("placeholder", {"digest": digest, "text": "请在【具体日期】前反馈"}, {}, "占位符"),
        ]
        for name, payload, extra, want in cases:
            with self.subTest(name):
                ctx = extra.pop("ctx", self.jctx)
                ok, msg = self.owner.web_act(
                    ctx,
                    record["id"],
                    "send",
                    payload,
                    owner=extra.get("owner", True),
                    chat_id=extra.get("chat_id", "oc_owner"),
                )
                self.assertFalse(ok)
                self.assertIn(want, msg)
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")

        # Uncertain draft is never resent.
        records.move(self.state, records.move(self.state, record, "sending"), "uncertain", reason="超时")
        ok, msg = self.owner.web_act(self.jctx, record["id"], "send", {"digest": digest}, owner=True, chat_id="oc_owner")
        self.assertFalse(ok)
        self.assertIn("不会自动重发", msg)

    def test_unsent_draft_can_be_edited_and_resent_from_web(self):
        web_send = mock.Mock(side_effect=[
            {"ok": False, "submitted": False, "type": "failed", "error": "网络波动"},
            {"ok": True, "submitted": True, "message_id": "om_retry_ok"},
        ])
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        record = self.draft()

        ok, _ = self.owner.web_act(self.jctx, record["id"], "send", {"digest": records.digest(record["text"])}, owner=True, chat_id="oc_owner")
        self.assertTrue(ok)
        self.join_sends()
        unsent = records.read(self.state, record["id"])
        self.assertEqual(unsent["status"], "unsent")

        ok, msg = self.owner.web_act(
            self.jctx,
            record["id"],
            "send",
            {"digest": records.digest(unsent["text"]), "text": "重试版正文"},
            owner=True,
            chat_id="oc_owner",
        )
        self.assertTrue(ok, msg)
        self.join_sends()
        sent = records.read(self.state, record["id"])
        self.assertEqual((sent["status"], sent["text"], sent["attempts"]), ("sent", "重试版正文", 2))

    def test_concurrent_web_and_feishu_send_only_dispatches_once(self):
        web_send = mock.Mock(return_value={"ok": True, "submitted": True, "message_id": "om_once"})
        self.enterContext(mock.patch.object(self.proxy.web, "web_send", web_send))
        record = self.draft()
        digest = records.digest(record["text"])
        barrier = threading.Barrier(2)
        results: dict[str, object] = {}

        def do_web():
            barrier.wait(timeout=5)
            results["web"] = self.owner.web_act(self.jctx, record["id"], "send", {"digest": digest}, owner=True, chat_id="oc_owner")

        def do_card():
            barrier.wait(timeout=5)
            results["card"] = self.click(record, SEND, box=record["text"], text=digest)

        t1 = threading.Thread(target=do_web)
        t2 = threading.Thread(target=do_card)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.join_sends()

        web_ok = results["web"][0]
        card_ok = results["card"] == "owner_send"
        self.assertNotEqual(web_ok, card_ok, f"expected exactly one winner, got {results}")
        self.assertEqual(web_send.call_count, 1)
        self.assertEqual(records.read(self.state, record["id"])["status"], "sent")

    def test_drop_refreshes_cards_notifies_on_card_failure_and_triggers_websync(self):
        record = self.draft()
        self.changed.clear()
        err = Failure("network_timeout", retryable=True, ambiguous=True)

        def fail_put(*args, **kwargs):
            set_failure(err)
            return None

        self.lark.api.side_effect = fail_put
        self.app.messenger.tell_not_updated = mock.Mock()

        ok, msg = self.owner.web_act(self.jctx, record["id"], "drop", {}, owner=True, operator_id="ou_me", chat_id="oc_owner")
        self.assertTrue(ok, msg)
        self.assertEqual(records.read(self.state, record["id"])["status"], "declined")
        self.app.messenger.tell_not_updated.assert_called_once()
        self.assertIn("已作废", self.app.messenger.tell_not_updated.call_args.kwargs.get("where", ""))
        self.assertIn("不发了", json.dumps(self.app.messenger.patch_card.call_args.args[2], ensure_ascii=False))
        self.assertEqual(self.changed, [TOPIC])

    def test_pick_in_choose_state_moves_to_drafted_and_refuses_send_before_pick(self):
        z1 = user("ou_z1", "张敏", email="zm1@example.com", department="算法", p2p_chat_id="oc_z1")
        z2 = user("ou_z2", "张敏", email="zm2@example.com", department="平台", p2p_chat_id="oc_z2")
        record = self.draft(to={"name": "张敏"}, people=(z1, z2))
        self.assertEqual(record["view"]["state"], "choose")
        self.changed.clear()

        ok, msg = self.owner.web_act(self.jctx, record["id"], "send", {"digest": records.digest(record["text"])}, owner=True, chat_id="oc_owner")
        self.assertFalse(ok)
        self.assertIn("先选择收件人", msg)

        ok, msg = self.owner.web_act(self.jctx, record["id"], "pick", {"pick": 9}, owner=True, chat_id="oc_owner")
        self.assertFalse(ok)
        self.assertIn("不合法", msg)

        ok, msg = self.owner.web_act(self.jctx, record["id"], "pick", {"pick": 1}, owner=True, chat_id="oc_owner")
        self.assertTrue(ok, msg)
        picked = records.read(self.state, record["id"])
        self.assertEqual(picked["recipient"]["open_id"], "ou_z2")
        self.assertEqual(picked["candidates"], [])
        self.assertEqual(picked["view"]["state"], "drafted")
        self.assertEqual(self.changed, [TOPIC])

        # Second pick is refused once already chosen.
        ok, msg = self.owner.web_act(self.jctx, record["id"], "pick", {"pick": 0}, owner=True, chat_id="oc_owner")
        self.assertFalse(ok)
        self.assertIn("无需再选", msg)

    def test_ask_queues_on_source_topic_and_leaves_draft_untouched(self):
        record = self.draft()
        self.changed.clear()
        api_before = self.lark.api.call_count
        queue_ask = mock.Mock(return_value=SimpleNamespace(job_id=77))
        fake_app = SimpleNamespace(questions=SimpleNamespace(queue_ask=queue_ask))
        self.proxy.topics = SimpleNamespace(target=mock.Mock(return_value=(fake_app, self.jctx, None)))

        ok, msg = self.owner.web_act(self.jctx, record["id"], "ask", {"words": "  先核对下日期  "}, owner=True, operator_id="ou_me", op_id="op-ask-1", chat_id="oc_owner")
        self.assertTrue(ok, msg)
        queue_ask.assert_called_once()
        self.assertEqual(queue_ask.call_args.args[2], "先核对下日期")
        self.assertEqual(records.read(self.state, record["id"])["status"], "drafted")
        self.assertEqual(self.lark.api.call_count, api_before)
        self.assertEqual(self.changed, [])

        # Missing topic returns explicit error without raising.
        self.proxy.topics.target.return_value = None
        ok, msg = self.owner.web_act(self.jctx, record["id"], "ask", {"words": "再问一句"}, owner=True, chat_id="oc_owner")
        self.assertFalse(ok)
        self.assertIn("找不到了", msg)

    def test_withdraw_supersede_and_feishu_clicks_notify_websync(self):
        self.draft()
        self.changed.clear()
        self.owner.withdraw(self.jctx, {"topic_id": TOPIC, "job_id": 10}, "zs")
        self.assertEqual(self.changed, [TOPIC])

        self.changed.clear()
        self.finished([{"id": "k1", "to": {"email": "zhangsan@example.com"}, "text": "旧版"}], key="om_w1")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_w1", job_id=11, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        self.changed.clear()
        self.finished([{"id": "k1", "to": {"email": "zhangsan@example.com"}, "text": "新版"}], key="om_w2")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id="om_w2", job_id=12, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        # Superseding old draft + creating new draft both trigger on_change.
        self.assertGreaterEqual(self.changed.count(TOPIC), 2)


class PluginOwnerSendTests(OwnerSendCase):
    """End-to-end zero-config v1 plugin search, group send, allow_open_p2p, login hints and LEAD/RELAY drafting."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict("os.environ", {"COVEY_DATA_HOME": ""}))
        self._install_demo_plugin()
        # Clear legacy COVEY_PROXY_PROFILE to prove zero-config operation without lark-cli profile.
        from covey.core import proxy as proxy_records
        proxy_records.write_settings(self.state, {**proxy_records.read_settings(self.state), "user_profile": ""})
        self.snap = {"status": "running", "auth_state": "signed_in"}
        self.rpc_calls: list[tuple[str, str, dict, bool]] = []
        self.rpc_handler = mock.Mock(side_effect=self._default_rpc)
        self.fake_sup = mock.MagicMock()
        self.fake_sup.get_managed.return_value.snapshot.side_effect = lambda: dict(self.snap)
        self.fake_sup.call.side_effect = self._call_rpc
        self.app.runtime.plugins = SimpleNamespace(supervisor=self.fake_sup)

    def _install_demo_plugin(self, *, workbench_caps=None):
        from covey.core import plugin_store

        paths = plugin_store.PluginPaths(data_home=self.state.parent, state_dir=self.state)
        plugin_store.ensure_layout(paths)
        vdir = paths.plugin_version_dir("demo-im", "1.0.0")
        vdir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "manifest_version": 1, "id": "demo-im", "name": "示例消息插件", "version": "1.0.0",
            "description": "通用测试消息插件", "publisher": "test", "homepage": "https://example.com/demo-im",
            "license": "MIT", "official_protocol": True,
            "engines": {"covey": ">=0.3.1", "plugin_protocol": 1},
            "runtime": {"kind": "python_venv", "entry": ["run.py"], "activation": "on_startup"},
            "contributes": {
                "connector": {"id": "demo-im", "capabilities": ["status", "auth", "write_actions"],
                              "connection_provider": "demo-web", "write_actions": ["proxy_send", "owner_send"]},
                "workbench": [{
                    "id": "messages", "title": "消息", "short_title": "消息", "icon": "message-square",
                    "template": "im_chat", "badge_mode": "dot",
                    "capabilities": workbench_caps if workbench_caps is not None else {
                        "search_contacts": True, "search_chats": True, "chat_info": True,
                    },
                }],
            },
            "permissions": {
                "network_hosts": ["api.example.com"], "local_data": False,
                "write_confirmation": "confirm_always", "risk_level": "low", "summary": ["测试代发与查人查群"],
            },
        }
        (vdir / "covey-plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
        (vdir / "run.py").write_text("# stub\n")
        paths.registry_file.write_text(json.dumps({
            "schema_version": 1, "plugins": {
                "demo-im": {"id": "demo-im", "name": "示例消息插件", "current_version": "1.0.0", "enabled": True},
            },
        }, ensure_ascii=False))
        self.plugin_paths = paths

    def _call_rpc(self, pid, method, params=None, **kwargs):
        self.rpc_calls.append((pid, method, dict(params or {}), bool(kwargs.get("is_write", False))))
        return self.rpc_handler(pid, method, params or {}, **kwargs)

    @staticmethod
    def _default_rpc(_pid, method, params, **_kwargs):
        if method == "im.contacts_search":
            q = params.get("query", "")
            if q in ("新人", "newbie@example.com"):
                return {"contacts": [{"contact_id": "71001", "kind": "user", "name": "新人", "subtitle": "架构组"}]}
            if q == "张三":
                return {"contacts": [
                    {"contact_id": "71002", "open_id": "ou_zs", "kind": "user", "name": "张三",
                     "subtitle": "算法部", "existing_chat_id": "oc_zs"},
                ]}
            return {"contacts": []}
        if method == "im.chats_search":
            q = params.get("query", "")
            if q == "算法群":
                return {"chats": [{"chat_id": "76001", "open_chat_id": "oc_algo", "chat_type": "group",
                                   "title": "算法群", "member_count": 18}]}
            if q == "研发":
                return {"chats": [
                    {"chat_id": "76002", "open_chat_id": "oc_dev1", "chat_type": "group", "title": "研发一组", "member_count": 12},
                    {"chat_id": "76003", "open_chat_id": "oc_dev2", "chat_type": "group", "title": "研发二组", "member_count": 25},
                ]}
            return {"chats": []}
        if method == "im.chat_info":
            return {"chat": {"chat_id": params.get("chat_id"), "open_chat_id": "oc_info",
                             "chat_type": "group", "title": "值班群"}}
        if method == "connector.send_proxy":
            return {"outcome": "SENT", "message_id": "om_plugin_sent", "create_time": 1700000000000}
        raise AssertionError(f"unexpected rpc {method}")

    def test_zero_config_new_p2p_sends_allow_open_p2p_and_auto_proxy_does_not(self):
        self.finished([{"id": "new1", "to": {"name": "新人"}, "text": "你好，同步一下进度", "why": "首次联系"}])
        self.owner.collect(self.job, self.ctx)
        record = records.read(self.state, records.record_id(KEY, "new1"))
        self.assertEqual(record["status"], "drafted")
        self.assertEqual(record["recipient"]["user_id"], "71001")
        self.assertEqual(record["recipient"]["chat_id"], "")

        self.assertEqual(self.click(record, SEND, box="你好，同步一下进度", text=records.digest("你好，同步一下进度")), "owner_send")
        sent = records.read(self.state, record["id"])
        self.assertEqual(sent["status"], "sent")
        send_calls = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"]
        self.assertEqual(len(send_calls), 1)
        payload = send_calls[0][2]
        self.assertEqual(payload["kind"], "p2p")
        self.assertEqual(payload["user_id"], "71001")
        self.assertEqual(payload["chat_id"], "")
        self.assertIs(payload["allow_open_p2p"], True)

        # Auto-proxy replies through PluginProxySender never set allow_open_p2p.
        self.rpc_calls.clear()
        res = self.proxy.web.web_send(
            self.ctx, {}, {"kind": "p2p", "target": "ou_zs", "chat_id": "oc_zs"},
            {"id": "b1", "attempts": 1, "messages": [{"id": "om_1", "type": "text", "position": "1"}]}, "收到",
        )
        self.assertTrue(res["ok"])
        auto_payload = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"][0][2]
        self.assertNotIn("allow_open_p2p", auto_payload)

    def test_group_name_search_multi_group_pick_and_group_send(self):
        # Single group match via {"group": ...} sends kind="group" without allow_open_p2p or reply_to.
        self.finished([{"id": "g1", "to": {"group": "算法群"}, "text": "版本已上线", "why": "群内同步"}], key="om_g1")
        self.owner.collect(SimpleNamespace(message_id="om_g1", job_id=10, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_g1", "g1"))
        self.assertEqual(rec["status"], "drafted")
        self.assertEqual(rec["recipient"]["kind"], "group")
        self.assertEqual(rec["recipient"]["chat_id"], "76001")
        self.assertEqual(rec["recipient"]["open_chat_id"], "oc_algo")
        self.assertIn("（群）", json.dumps(module.owner_send_card(rec, rec["view"]), ensure_ascii=False))

        self.assertEqual(self.click(rec, SEND, box="版本已上线", text=records.digest("版本已上线")), "owner_send")
        self.assertEqual(records.read(self.state, rec["id"])["status"], "sent")
        payload = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"][-1][2]
        self.assertEqual(payload["kind"], "group")
        self.assertEqual(payload["chat_id"], "76001")
        self.assertEqual(payload["user_id"], "")
        self.assertNotIn("allow_open_p2p", payload)
        self.assertNotIn("reply_to", payload)

        # Multiple matching groups via {"chat_name": ...} offer group candidates to pick.
        self.finished([{"id": "g2", "to": {"chat_name": "研发"}, "text": "请看方案", "why": "群讨论"}], key="om_g2")
        self.owner.collect(SimpleNamespace(message_id="om_g2", job_id=11, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        multi = records.read(self.state, records.record_id("om_g2", "g2"))
        self.assertEqual(multi["view"]["state"], "choose")
        self.assertEqual(len(multi["candidates"]), 2)
        card_json = json.dumps(module.owner_send_card(multi, multi["view"]), ensure_ascii=False)
        self.assertIn("找到多个群", card_json)
        self.assertIn("研发二组 · 25 人", card_json)
        self.assertEqual(self.click(multi, PICK, pick=1), "owner_send_pick")
        picked = records.read(self.state, multi["id"])
        self.assertEqual(picked["recipient"]["chat_id"], "76003")
        self.assertEqual(picked["recipient"]["open_chat_id"], "oc_dev2")
        self.assertEqual(picked["recipient"]["kind"], "group")

    def test_email_lookup_without_email_field_and_fallback_to_im_search_and_chat_info(self):
        # Contact row carries department in subtitle and omits email: single hit still resolves cleanly.
        self.finished([{"id": "e1", "to": {"email": "newbie@example.com"}, "text": "发邮件查人", "why": "同步"}], key="om_e1")
        self.owner.collect(SimpleNamespace(message_id="om_e1", job_id=12, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        self.assertEqual(records.read(self.state, records.record_id("om_e1", "e1"))["recipient"]["user_id"], "71001")

        # chat_id lookup uses plugin im.chat_info without COVEY_PROXY_PROFILE.
        self.finished([{"id": "c1", "to": {"chat_id": "oc_info"}, "text": "值班同步", "why": "群通知"}], key="om_c1")
        self.owner.collect(SimpleNamespace(message_id="om_c1", job_id=13, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec_c = records.read(self.state, records.record_id("om_c1", "c1"))
        self.assertEqual((rec_c["recipient"]["kind"], rec_c["recipient"]["name"]), ("group", "值班群"))

        # When im.chats_search returns ERR_METHOD_NOT_FOUND, falls back to im.search.
        from covey.core import plugin_rpc

        def fallback_rpc(_pid, method, params, **_kwargs):
            if method == "im.chats_search":
                raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_METHOD_NOT_FOUND, "not implemented")
            if method == "im.search":
                return {"chats": [{"chat_id": "oc_agg", "chat_type": "group", "title": "聚合群"}]}
            return self._default_rpc(_pid, method, params)

        self.rpc_handler.side_effect = fallback_rpc
        self.finished([{"id": "g3", "to": {"group": "聚合群"}, "text": "聚合查群", "why": "测试"}], key="om_g3")
        self.owner.collect(SimpleNamespace(message_id="om_g3", job_id=14, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        self.assertEqual(records.read(self.state, records.record_id("om_g3", "g3"))["recipient"]["chat_id"], "oc_agg")

    def test_signed_out_keeps_draft_as_unsent_with_clear_login_guidance_and_resends_after_login(self):
        from covey.core import plugin_rpc

        self.snap = {"status": "running", "auth_state": "signed_out"}

        def rpc_when_out(pid, method, params, **kwargs):
            if self.snap["auth_state"] != "signed_in" and method.startswith("im."):
                raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_AUTH_EXPIRED, "未登录", kind="auth_expired")
            return self._default_rpc(pid, method, params, **kwargs)

        self.rpc_handler.side_effect = rpc_when_out
        self.finished([{"id": "u1", "to": {"name": "张三"}, "text": "明天联调", "why": "提醒"}], key="om_u1")
        self.owner.collect(SimpleNamespace(message_id="om_u1", job_id=15, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_u1", "u1"))
        # Saved as unsent (NOT declined), with clear workbench plugin login guidance and no COVEY_PROXY_PROFILE error.
        self.assertEqual(rec["status"], "unsent")
        self.assertIn("设置 → 插件", rec["reason"])
        self.assertNotIn("COVEY_PROXY_PROFILE", rec["reason"])
        self.assertNotIn("send_as_user", rec["reason"])
        card_json = json.dumps(module.owner_send_card(rec, rec["view"]), ensure_ascii=False)
        self.assertIn("工作台「设置 → 插件」扫码登录", card_json)
        self.assertIn("重新发送", card_json)

        # Clicking resend before logging in stays unsent without calling connector.send_proxy.
        self.rpc_calls.clear()
        self.assertEqual(self.click(rec, SEND, box="明天联调", text=records.digest("明天联调")), "owner_send")
        self.assertEqual([c for c in self.rpc_calls if c[1] == "connector.send_proxy"], [])
        self.assertEqual(records.read(self.state, rec["id"])["status"], "unsent")

        # After scanning QR to sign in, clicking resend resolves recipient and sends!
        self.snap = {"status": "running", "auth_state": "signed_in"}
        rec = records.read(self.state, rec["id"])
        self.assertEqual(self.click(rec, SEND, box="明天联调", text=records.digest("明天联调")), "owner_send")
        final = records.read(self.state, rec["id"])
        self.assertEqual(final["status"], "sent")
        self.assertEqual(final["recipient"]["chat_id"], "oc_zs")

    def test_expired_login_with_cached_recipient_shows_pre_notice_and_blocks_send_until_relogin(self):
        self.snap = {"status": "running", "auth_state": "expired"}
        self.finished([{"id": "x1", "to": {"name": "张三"}, "text": "查收文档", "why": "交付"}], key="om_x1")
        self.owner.collect(SimpleNamespace(message_id="om_x1", job_id=16, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_x1", "x1"))
        self.assertEqual(rec["status"], "drafted")
        self.assertIn("扫码登录", rec["view"].get("auth_notice", ""))
        card_json = json.dumps(module.owner_send_card(rec, rec["view"]), ensure_ascii=False)
        self.assertIn("设置 → 插件", card_json)

        # Sending while expired is caught by pre-check without invoking connector.send_proxy.
        self.rpc_calls.clear()
        self.assertEqual(self.click(rec, SEND, box="查收文档", text=records.digest("查收文档")), "owner_send")
        self.assertEqual([c for c in self.rpc_calls if c[1] == "connector.send_proxy"], [])
        unsent = records.read(self.state, rec["id"])
        self.assertEqual(unsent["status"], "unsent")
        self.assertIn("设置 → 插件", unsent["reason"])

    def test_lead_and_relay_turns_draft_cards_with_source_label(self):
        from covey.core import turn_source

        for key, source, expected_label in (
            ("om_lead1", turn_source.stamp("lead", origin={"topic": "l1"}), "专项负责人派发"),
            ("om_relay1", turn_source.stamp("relay"), "管家转交"),
        ):
            with self.subTest(source=expected_label):
                self.finished([{"id": f"d-{key}", "to": {"name": "张三"}, "text": "同步结论", "why": "推进"}],
                              key=key, sender_id="", turn_source=source)
                self.owner.collect(
                    SimpleNamespace(message_id=key, job_id=20, topic_id=TOPIC, chat_id="oc_owner",
                                    sender_id="", turn_source=source),
                    self.ctx,
                )
                rec = records.read(self.state, records.record_id(key, f"d-{key}"))
                self.assertEqual(rec["status"], "drafted")
                self.assertEqual(rec["draft_source"], expected_label)
                card_json = json.dumps(module.owner_send_card(rec, rec["view"]), ensure_ascii=False)
                self.assertIn(f"来自 T9「通知」（{expected_label}）", card_json)

    def test_resend_after_login_switches_to_choose_when_multiple_candidates_match(self):
        from covey.core import plugin_rpc

        self.snap = {"status": "running", "auth_state": "signed_out"}

        def rpc_multi(pid, method, params, **kwargs):
            if self.snap["auth_state"] != "signed_in" and method.startswith("im."):
                raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_AUTH_EXPIRED, "未登录", kind="auth_expired")
            return self._default_rpc(pid, method, params, **kwargs)

        self.rpc_handler.side_effect = rpc_multi
        self.finished([{"id": "m1", "to": {"group": "研发"}, "text": "群同步", "why": "同步"}], key="om_m1")
        self.owner.collect(SimpleNamespace(message_id="om_m1", job_id=21, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_m1", "m1"))
        self.assertEqual(rec["status"], "unsent")

        # After signing in, clicking resend resolves 2 groups and switches card to choose instead of guessing.
        self.snap = {"status": "running", "auth_state": "signed_in"}
        self.assertEqual(self.click(rec, SEND, box="群同步", text=records.digest("群同步")), "owner_send")
        chosen_wait = records.read(self.state, rec["id"])
        self.assertEqual(chosen_wait["status"], "drafted")
        self.assertEqual(chosen_wait["view"]["state"], "choose")
        self.assertEqual(len(chosen_wait["candidates"]), 2)

    def test_multi_track_web_signed_in_sends_even_when_secondary_track_signed_out(self):
        # Install a multi-track plugin whose primary track is signed_in while the secondary track is signed_out.
        from covey.core import plugin_cache

        vdir = self.plugin_paths.plugin_version_dir("demo-im", "1.0.0")
        mpath = vdir / "covey-plugin.json"
        mdata = json.loads(mpath.read_text(encoding="utf-8"))
        mdata["auth"] = {
            "connection_provider": "demo-web",
            "mode": "multi_step",
            "supported_steps": ["qr", "scanned"],
            "requires_login_after_install": False,
            "tracks": [
                {"id": "web_enhanced", "label": "扫码登录", "unofficial": True},
                {"id": "official_ro", "label": "只读授权", "connection_provider": "demo-cli"},
            ],
        }
        mdata["permissions"]["connections"] = ["demo-web", "demo-cli"]
        mpath.write_text(json.dumps(mdata, ensure_ascii=False), encoding="utf-8")
        plugin_cache.changed()

        for secondary in ("signed_out", "expired", "error"):
            with self.subTest(secondary=secondary):
                self.snap = {
                    "status": "running",
                    "auth_state": secondary,
                    "auth_tracks": {"web_enhanced": "signed_in", "official_ro": secondary},
                }
                self.rpc_calls.clear()
                self.assertEqual(self.proxy.web.problems(self.ctx, {"user_profile": ""}), [])
                key = f"om_mt_{secondary}"
                self.finished([{"id": f"mt-{secondary}", "to": {"name": "新人"}, "text": "纯网页直发", "why": "验证"}], key=key)
                self.owner.collect(SimpleNamespace(message_id=key, job_id=30, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
                rec = records.read(self.state, records.record_id(key, f"mt-{secondary}"))
                self.assertEqual(rec["status"], "drafted")
                self.assertNotIn("auth_notice", rec.get("view") or {})
                self.assertEqual(self.click(rec, SEND, box="纯网页直发", text=records.digest("纯网页直发")), "owner_send")
                self.assertEqual(records.read(self.state, rec["id"])["status"], "sent")
                send_calls = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"]
                self.assertEqual(len(send_calls), 1)

    def test_send_prefers_numeric_user_and_chat_ids_with_open_id_fallback(self):
        def id_rpc(_pid, method, params, **_kwargs):
            if method == "im.contacts_search":
                q = params.get("query", "")
                if q == "双编号":
                    return {"contacts": [{"contact_id": "7000999", "open_id": "ou_stale", "kind": "user", "name": "双编号"}]}
                if q == "仅开放":
                    return {"contacts": [{"open_id": "ou_only", "kind": "user", "name": "仅开放"}]}
            if method == "im.chats_search":
                if params.get("query") == "仅开放群":
                    return {"chats": [{"open_chat_id": "oc_only_grp", "chat_type": "group", "title": "仅开放群"}]}
            return self._default_rpc(_pid, method, params)

        self.rpc_handler.side_effect = id_rpc

        # User with both numeric contact_id and open_id: keeps both and sends pure numeric user_id.
        self.finished([{"id": "n1", "to": {"name": "双编号"}, "text": "发给数字ID", "why": "测试"}], key="om_n1")
        self.owner.collect(SimpleNamespace(message_id="om_n1", job_id=31, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec1 = records.read(self.state, records.record_id("om_n1", "n1"))
        self.assertEqual((rec1["recipient"]["user_id"], rec1["recipient"]["open_id"]), ("7000999", "ou_stale"))
        self.assertEqual(self.click(rec1, SEND, box="发给数字ID", text=records.digest("发给数字ID")), "owner_send")
        p1 = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"][-1][2]
        self.assertEqual(p1["user_id"], "7000999")

        # User with open_id only falls back to open_id.
        self.finished([{"id": "n2", "to": {"name": "仅开放"}, "text": "回退开放ID", "why": "测试"}], key="om_n2")
        self.owner.collect(SimpleNamespace(message_id="om_n2", job_id=32, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec2 = records.read(self.state, records.record_id("om_n2", "n2"))
        self.assertEqual(self.click(rec2, SEND, box="回退开放ID", text=records.digest("回退开放ID")), "owner_send")
        p2 = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"][-1][2]
        self.assertEqual(p2["user_id"], "ou_only")

        # Group with open_chat_id only falls back to open_chat_id.
        self.finished([{"id": "n3", "to": {"group": "仅开放群"}, "text": "回退开放群ID", "why": "测试"}], key="om_n3")
        self.owner.collect(SimpleNamespace(message_id="om_n3", job_id=33, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec3 = records.read(self.state, records.record_id("om_n3", "n3"))
        self.assertEqual(self.click(rec3, SEND, box="回退开放群ID", text=records.digest("回退开放群ID")), "owner_send")
        p3 = [c for c in self.rpc_calls if c[1] == "connector.send_proxy"][-1][2]
        self.assertEqual(p3["chat_id"], "oc_only_grp")

    def test_explicit_chat_id_not_found_or_bridge_failed_never_falls_back_to_p2p(self):
        from covey.core import plugin_rpc

        def chat_info_rpc(_pid, method, params, **_kwargs):
            if method == "im.chat_info":
                cid = params.get("chat_id")
                if cid == "oc_bridge_fail":
                    # Contains "未就绪" in non-auth bridge text: must still resolve as unresolved, not unsent or p2p.
                    raise plugin_rpc.PluginRpcError(
                        plugin_rpc.ERR_INVALID_REQUEST,
                        "无法将 oc_bridge_fail 换算为网页数字会话 ID（本机未就绪 lark-cli 且本地无缓存映射）",
                    )
                if cid == "oc_empty":
                    return {"chat": None}
                if cid == "oc_no_type":
                    return {"chat": {"chat_id": "76099", "open_chat_id": "oc_no_type", "title": "无类型会话"}}
            return self._default_rpc(_pid, method, params)

        self.rpc_handler.side_effect = chat_info_rpc

        self.finished([{"id": "cf1", "to": {"chat_id": "oc_bridge_fail", "name": "研发大群"}, "text": "群通知", "why": "测试"}], key="om_cf1")
        self.owner.collect(SimpleNamespace(message_id="om_cf1", job_id=34, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        r1 = records.read(self.state, records.record_id("om_cf1", "cf1"))
        self.assertEqual((r1["status"], r1["view"]["state"], r1["recipient"]), ("declined", "unresolved", {}))
        self.assertIn("改写群名或对方姓名", r1["reason"])

        self.finished([{"id": "cf2", "to": {"chat_id": "oc_empty"}, "text": "群通知", "why": "测试"}], key="om_cf2")
        self.owner.collect(SimpleNamespace(message_id="om_cf2", job_id=35, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        r2 = records.read(self.state, records.record_id("om_cf2", "cf2"))
        self.assertEqual((r2["status"], r2["view"]["state"], r2["recipient"]), ("declined", "unresolved", {}))
        self.assertIn("改写群名或对方姓名", r2["reason"])

        # Missing chat_type aligns with legacy CLI default ("p2p" unless group target was specified).
        self.finished([{"id": "cf3", "to": {"chat_id": "oc_no_type"}, "text": "无类型", "why": "测试"}], key="om_cf3")
        self.owner.collect(SimpleNamespace(message_id="om_cf3", job_id=36, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        r3 = records.read(self.state, records.record_id("om_cf3", "cf3"))
        self.assertEqual((r3["status"], r3["recipient"]["kind"], r3["recipient"]["chat_id"], r3["recipient"]["open_chat_id"]),
                         ("drafted", "p2p", "76099", "oc_no_type"))

    def test_resend_multi_candidate_refreshes_top_card_and_not_found_closes_unsent_loop(self):
        from covey.core import plugin_rpc

        self.app.messenger.patch_card = mock.Mock(return_value=True)
        self.snap = {"status": "running", "auth_state": "signed_out"}

        def rpc_gated(pid, method, params, **kwargs):
            if self.snap["auth_state"] != "signed_in" and method.startswith("im."):
                raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_AUTH_EXPIRED, "未登录", kind="auth_expired")
            return self._default_rpc(pid, method, params, **kwargs)

        self.rpc_handler.side_effect = rpc_gated

        # 1) Multi-candidate resend after login refreshes top card to choose, then pick refreshes to drafted.
        self.finished([{"id": "rt1", "to": {"group": "研发"}, "text": "多群重发", "why": "同步"}], key="om_rt1")
        self.owner.collect(SimpleNamespace(message_id="om_rt1", job_id=37, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_rt1", "rt1"))
        self.assertEqual(rec["status"], "unsent")
        self.assertEqual(rec.get("top_message_id"), "om_line")

        self.snap = {"status": "running", "auth_state": "signed_in"}
        self.app.messenger.patch_card.reset_mock()
        self.assertEqual(self.click(rec, SEND, box="多群重发", text=records.digest("多群重发")), "owner_send")
        choosing = records.read(self.state, rec["id"])
        self.assertEqual((choosing["status"], choosing["view"]["state"]), ("drafted", "choose"))
        self.assertEqual(self.app.messenger.patch_card.call_count, 1)
        top_choose_json = json.dumps(self.app.messenger.patch_card.call_args.args[2], ensure_ascii=False)
        self.assertIn("先选收件人", top_choose_json)

        self.app.messenger.patch_card.reset_mock()
        self.assertEqual(self.click(choosing, PICK, pick=0), "owner_send_pick")
        self.assertEqual(self.app.messenger.patch_card.call_count, 1)
        top_drafted_json = json.dumps(self.app.messenger.patch_card.call_args.args[2], ensure_ascii=False)
        self.assertIn("等你确认", top_drafted_json)

        # 2) Resend after login when nobody matches transitions to declined/unresolved (no infinite unsent loop).
        self.snap = {"status": "running", "auth_state": "signed_out"}
        self.finished([{"id": "rt2", "to": {"name": "查无此人"}, "text": "找不到", "why": "测试"}], key="om_rt2")
        self.owner.collect(SimpleNamespace(message_id="om_rt2", job_id=38, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec2 = records.read(self.state, records.record_id("om_rt2", "rt2"))
        self.assertEqual(rec2["status"], "unsent")

        self.snap = {"status": "running", "auth_state": "signed_in"}
        self.app.messenger.patch_card.reset_mock()
        self.assertEqual(self.click(rec2, SEND, box="找不到", text=records.digest("找不到")), "owner_send")
        closed = records.read(self.state, rec2["id"])
        self.assertEqual((closed["status"], closed["view"]["state"]), ("declined", "unresolved"))
        self.assertEqual(self.app.messenger.patch_card.call_count, 1)
        top_unres_json = json.dumps(self.app.messenger.patch_card.call_args.args[2], ensure_ascii=False)
        self.assertIn("没找到收件人", top_unres_json)
        # Clicking send again is cleanly rejected as stale.
        self.assertEqual(self.click(closed, SEND, box="找不到", text=records.digest("找不到")), "owner_send_stale")

    def test_unsent_card_deduplicates_plugin_login_guidance(self):
        # Reason already contains plugin login guidance: card must NOT render a duplicate guidance note.
        rec_full = {
            "id": "a" * 32, "status": "unsent", "text": "你好", "to": {"name": "张三"}, "recipient": {},
            "reason": "插件 示例消息插件 未登录或登录已过期，请先到工作台「设置 → 插件」扫码登录，再点“重新发送”",
        }
        full_json = json.dumps(module.owner_send_card(rec_full, {"state": "unsent"}), ensure_ascii=False)
        self.assertEqual(full_json.count("设置 → 插件"), 1)

        # Short auth reason without plugin guidance still renders the plugin guidance note once.
        rec_short = {
            "id": "b" * 32, "status": "unsent", "text": "你好", "to": {"name": "张三"}, "recipient": {},
            "reason": "登录已失效",
        }
        short_json = json.dumps(module.owner_send_card(rec_short, {"state": "unsent"}), ensure_ascii=False)
        self.assertEqual(short_json.count("设置 → 插件"), 1)

    def test_legacy_cli_fallback_supports_group_name_only_when_no_plugin_search(self):
        # Remove plugin registry so no plugin search is available, and provide COVEY_PROXY_PROFILE.
        self.plugin_paths.registry_file.unlink()
        from covey.core import plugin_cache, proxy as proxy_records
        plugin_cache.changed()
        proxy_records.write_settings(self.state, {**proxy_records.read_settings(self.state), "user_profile": "me"})
        self.finished([{"id": "lg1", "to": {"group": "旧群"}, "text": "回退查群", "why": "兼容"}], key="om_lg1")
        with mock.patch("covey.app.proxy.proxy_commands.user_cli",
                        lark(chats=[{"chat_id": "oc_old_grp", "name": "旧群"}])):
            self.owner.collect(SimpleNamespace(message_id="om_lg1", job_id=22, topic_id=TOPIC, chat_id="oc_owner"), self.ctx)
        rec = records.read(self.state, records.record_id("om_lg1", "lg1"))
        self.assertEqual((rec["status"], rec["recipient"]["kind"], rec["recipient"]["chat_id"]),
                         ("drafted", "group", "oc_old_grp"))


if __name__ == "__main__":
    unittest.main()
