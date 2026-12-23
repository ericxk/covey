"""网页工作台的设置页 (app/web/web_settings.py; app/web/web_ops.py ``settings``; app/web/web_sync.py's ``settings`` item, COVEY_WEB=1): the page reads the
设置 card's tabs as the card draws them, and the few changes it may make go through the card's own code, so the card shows them too (and a
change on the card shows on the page). Only the owner; the rows the owner kept to Feishu are refused."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

FIXTURE = os.environ.get("COVEY_WEB_SETTINGS_FIXTURE", "")  # Writes the snapshot there (the page's local mirror uses it).
from unittest import mock

from support.world import UnifiedCase
from support.butler import switch_on
from covey.app.card_actions import GROUPS_RETIRED, WORKSPACE_KINDS, WORKSPACE_RETIRED
from covey.app import worktrees
from covey.app.web import web_settings, web_switch as web_switch_words
from covey.app.web import web_rules
from covey.app.butler.butler_env import ButlerEnv
from covey.app.web.web_ops import Ops
from covey.app.web import web_sync as web_sync_app
from covey.app.web.web_sync import WebSync
from covey.cards import settings_rows as cards
from covey.core import bg, butler_settings as settings, gateways, groups as group_records, plugin_gateways, repomap, revisits, role_rules, topic_repos, web_sync
from covey.core.file_lock import file_lock
from covey.core.jobs import records_dir, upsert_job_record
from covey.core.state import read_json, write_json
from covey.core.workspaces import config_path
from covey.core.defaults import RECOMMENDED



class SettingsCase(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.app.runtime.access.remember_owner_chat("dm")
        (self.root / ".git").mkdir(exist_ok=True)  # docs is a checkout: before repos.json the page lists only those (T870 Wave 3.5).
        write_json(config_path(self.ctx.state_dir), {"default": "project", "workspaces": {
            "project": str(self.work), "docs": str(self.root), "gone": str(self.root / "nope")}})
        switch_on(self)
        self.env = ButlerEnv(runtime=self.app.runtime, topics=self.app.topics, messenger=self.app.messenger, voice=self.app.voice,
                             state_dir=self.ctx.state_dir, profile=self.ctx.profile, settings=self.app.butler_env.settings)
        self.ops = Ops(self.env)
        self.web = self.ops.web_settings
        # The inbox does not wait for what it handed out (K6); these tests read an operation's outcome when its step returns.
        waits = mock.patch.object(web_sync_app, "OP_WAIT", 30.0)
        waits.start()
        self.addCleanup(waits.stop)

    def snap(self):
        return self.web.snapshot("dm")


class WebSettingsTest(SettingsCase):
    def row(self, tab, kind, data=None):
        data = (data or self.snap())["config"]  # 配置 (v22): its sections topic, main, lead and assist, and 更多.
        found = [r for r in (data[tab]["rows"] if tab in data else []) + data["more"] if r["kind"] == kind]
        self.assertEqual(len(found), 1, kind)
        return found[0]

    def op(self, operator="", **payload):
        """The page's ``settings`` op as Ops.run does it; ``operator``: someone the Bridge knows instead of the owner."""
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.runtime, "owner_open_id", operator or self.app.runtime.owner_open_id), \
                mock.patch.object(access, "is_owner", side_effect=lambda user, real=access.is_owner: real(user) and not operator):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_item_carries_about_the_cards_facts_with_the_state_dir_as_its_tail(self):
        about = self.snap()["about"]
        self.assertEqual(set(about), {"host", "harnesses", "down", "groups", "features", "extensions", "state_dir", "hosting"})
        self.assertIsInstance(about["host"], str)
        self.assertIsInstance(about["harnesses"], list)
        self.assertIsInstance(about["down"], list)
        self.assertIsInstance(about["extensions"], list)
        self.assertIn("summary", about["hosting"])
        # 22 条默认能力清单已退役，仅保留空数组保持老前端兼容
        self.assertEqual(about["groups"], [])
        self.assertEqual(about["features"], [])
        self.assertEqual(about["state_dir"], web_settings.tail(str(self.ctx.state_dir), web_settings.PATH_SIZE))  # The tail, as 常用路径's paths.
        self.assertNotIn("about", [tab["key"] for tab in self.snap()["tabs"]])  # A part of the item, no page of the card's.

    def test_about_that_cannot_be_read_is_left_out_not_pushed_as_an_error(self):
        with mock.patch("covey.app.panels.about_panel.facts", side_effect=OSError("slow disk")):
            data = self.web.snapshot("dm")
        self.assertNotIn("about", data)
        self.assertIn("config", data)

    def test_the_tabs_are_the_cards_in_its_order_and_say_what_holds(self):
        data = self.snap()
        if FIXTURE:
            with open(FIXTURE, "w") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
        from covey.app.proxy.proxy_send import available
        # 设备 only with nodes; 代答 only where a sender is (an extension's proxy_sender hook).
        # 配置 is one page, every section open.
        self.assertEqual([t["label"] for t in data["tabs"]], ["模型", "常用路径"] + (["代答"] if available() else []))
        # Data contract v34: the operations this Covey does, so the page shows 收尾、停止 and 不对 only where they are done.
        self.assertTrue({"project_finish", "project_stop", "memory_undo", "recover", "steps_fetch", "share_doc", "queue_edit", "bg_stop"} <= set(data["ops"]))
        self.assertEqual("owner_send_act" in data["ops"], available())
        # The handshake: the data contract version this Covey speaks (docs/compat.md 弃用预告).
        self.assertEqual(data["contract"], web_sync.CONTRACT_VERSION)
        self.assertNotIn("nodes", data)
        config = data["config"]
        self.assertEqual([config[part]["title"] for part in ("topic", "main")], ["新话题", "管家"])
        self.assertNotIn("review", config)  # 独立复核 was taken out (T937).
        self.assertTrue(config["summary"].startswith("新话题 "))
        topic = config["topic"]
        self.assertEqual([r["label"] for r in topic["rows"]][:1], ["Harness"])
        self.assertNotIn("脱敏", [r["label"] for r in topic["rows"] + config["main"]["rows"]])  # Taken out (T947).
        self.assertNotIn("redaction", data)
        for gone in ("工作区", "运行方式"):  # v43: a new topic starts in the home; the repositories are the 仓库 page's.
            self.assertNotIn(gone, [r["label"] for r in topic["rows"]])
        self.assertEqual(sorted(topic), ["note", "rows", "title"])  # v24: no 直接开工 row, start_note or trusted.
        self.assertEqual({r["label"]: r["line"] for r in topic["rows"]}.get("Harness"), 1)
        self.assertTrue(all(r["editable"] for r in topic["rows"] + config["more"]))
        self.assertEqual(config["more"][0]["label"], "Claude Code 子 Agent")  # Only Claude Code turns have them.
        butler = config["main"]
        self.assertEqual([r["label"] for r in butler["rows"]][0], "Harness")
        self.assertNotIn("工作区", [r["label"] for r in butler["rows"]])
        self.assertEqual([r["label"] for r in butler["rows"]][-1], "压缩阈值")  # T946: no 私聊顶层的消息 row.
        self.assertTrue(butler["on"])
        self.assertFalse(any("confirm" in r for r in butler["rows"]))
        self.assertEqual(data["repos"]["home"], {"tail": web_settings.tail(str(self.work), web_settings.PATH_SIZE)})  # v43: the 仓库 page; the old 工作区 page is still pushed.
        names = [w["name"] for w in data["workspace"]["items"]]
        self.assertEqual(names[0], "project")  # The default first, as on the card.
        gone = next(w for w in data["workspace"]["items"] if w["name"] == "gone")
        self.assertIn({"text": "目录不存在", "tone": "red"}, gone["tags"])
        self.assertNotIn("groups", data)  # The 群聊 page went with the card's tab (T987).

    def test_the_retired_review_section_is_not_pushed_and_its_old_rows_change_nothing(self):
        """独立复核 was taken out (T937): 配置 has no ``review`` and its title bar no 复核, with COVEY_REVIEW=1 left in a
        manifest too; a page drawn before it that changes one of its rows is told so and main-thread.json's ``review``
        stays as it was (an older release reads it)."""
        from covey.app.card_actions import REVIEW_KINDS, REVIEW_RETIRED
        path = self.ctx.state_dir / settings.FILE
        kept = {"harness": "agy", "model": "gemini-4-neon", "effort": "xhigh"}
        path.write_text(json.dumps({**json.loads(path.read_text() if path.exists() else "{}"), "review": kept}))
        with mock.patch.dict(os.environ, {"COVEY_REVIEW": "1"}):
            config = self.snap()["config"]
            self.assertNotIn("review", config)
            self.assertNotIn("复核", config["summary"])
            for kind in REVIEW_KINDS[1:]:  # The 设置 card's rows; the first is the answer card's button.
                with self.subTest(kind):
                    self.assertEqual(self.op(what="row", kind=kind, option="claude"), ("failed", REVIEW_RETIRED))
        self.assertEqual(json.loads(path.read_text())["review"], kept)

    def test_with_projects_on_the_butlers_section_is_the_leads_too(self):
        """T982: the butler and the projects' leads have one setting. With COVEY_PROJECTS=1 配置's ``main`` is titled 管家和负责人
        with the card's ROLES_NOTE and there is no ``lead`` (v36's section); a row of it from an older page is refused with
        LEAD_RETIRED, and the butler's rows say the leads follow too."""
        self.assertNotIn("lead", self.snap()["config"])
        self.assertEqual(self.snap()["config"]["main"]["title"], "管家")
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            found = self.snap()["config"]
            self.assertNotIn("lead", found)
            self.assertEqual((found["main"]["title"], found["main"]["note"]), (cards.ROLES, cards.ROLES_NOTE))
            self.assertIn("管家和负责人 ", found["summary"])
            self.assertEqual(self.op(what="row", kind=cards.LEAD_HARNESS, option="agy"), ("failed", cards.LEAD_RETIRED))
            self.assertEqual(self.op(what="row", kind=cards.COMPACT, option="100000"), ("done", web_rules.SAVED_ROLES))

    def test_the_assist_section_its_row_and_the_recent_calls_with_the_butler_on_or_off(self):
        """T884 辅助模型: 配置 has it whether the butler is on or not (the background calls run without it), its row changed on the
        page through the card's code, ``words`` what it runs on now, ``recent`` the latest outcome of each background feature
        (core/assist.py: who, the reason's code and words, ms, at; nothing the owner or a model said)."""
        from covey.app import assist
        from covey.core import assist as records
        records.settle(self.ctx.state_dir, feature="tidy", harness="codex", model="gpt-6-astra", code="authentication_error",
                       ms=900, manual=True)
        records.settle(self.ctx.state_dir, feature="track", harness="claude", model="haiku", ms=1200)
        assist.forget()
        section = self.snap()["config"]["assist"]
        self.assertEqual((section["title"], section["note"]), ("辅助模型", cards.ASSIST_NOTE))
        row, = section["rows"]
        self.assertEqual((row["kind"], row["current"], row["editable"]), (cards.ASSIST, cards.ASSIST_AUTO, True))
        values = [o["value"] for o in row["options"]]
        self.assertEqual((values[0], values[-1]), (cards.ASSIST_AUTO, cards.ASSIST_NONE))
        self.assertIn("claude", values)
        self.assertTrue(section["words"].startswith("现在：") or section["words"].startswith("现在用不了"), section["words"])
        self.assertEqual([(r["feature"], r["ok"], r["code"], r["words"]) for r in section["recent"]],
                         [("track", True, "", ""), ("tidy", False, "authentication_error", "登录失效或没有权限")])
        self.assertEqual(self.op(what="row", kind=cards.ASSIST, option=cards.ASSIST_NONE),
                         ("done", web_rules.SAVED_OF[cards.ASSIST]))
        self.assertTrue(settings.load(self.ctx.state_dir).assist.off)
        assist.forget()
        self.assertEqual(self.snap()["config"]["assist"]["words"], "不调模型，只按规则做。")
        self.assertEqual(self.op(what="row", kind=cards.ASSIST, option="claude")[0], "done")
        chosen = settings.load(self.ctx.state_dir).assist  # A Harness named takes its first model and that model's budget (T924).
        self.assertEqual((chosen.harness, bool(chosen.model)), ("claude", True))
        assist.forget()
        keys = [row["key"] for row in self.snap()["config"]["assist"]["rows"]]
        self.assertEqual(keys[0], "assist")
        self.assertIn("a_model", keys)
        self.assertIn("a_effort", keys)
        self.assertEqual(self.op(what="row", kind=cards.ASSIST_EFFORT, option="low")[0], "done")
        self.assertEqual(settings.load(self.ctx.state_dir).assist.effort, "low")
        self.assertEqual(self.op(what="row", kind=cards.ASSIST, option="nope"), ("failed", web_settings.GONE))
        with mock.patch.dict(os.environ, {"COVEY_BUTLER": "0"}):
            self.assertIn("assist", self.snap()["config"])
            self.assertEqual(self.op(what="row", kind=cards.ASSIST, option=cards.ASSIST_AUTO)[0], "done")
        self.assertEqual(settings.load(self.ctx.state_dir).assist, settings.AssistChoice())

    def test_a_background_call_pushes_the_settings_again(self):
        """T884: the 辅助模型's record (assist-state.json) is in the stamps the push watches; the page has no timed full snapshot."""
        from covey.core import assist as records
        before = self.web.stamps()
        records.settle(self.ctx.state_dir, feature="look", harness="claude", ms=10, manual=True)
        self.assertNotEqual(self.web.stamps(), before)

    def test_assist_settings_pushes_structured_health_and_expires_hard_error_without_new_writes(self):
        """Settings snapshot exposes structured last_result/current_gate/attention, and crossing the 15-minute
        hard-error window moves assist_stamp so the page updates from error to stale without probing any model."""
        from covey.app import assist
        from covey.core import assist as records

        t0 = 1_800_000_000.0
        self.op(what="row", kind=cards.ASSIST, option="claude")
        chosen = settings.load(self.ctx.state_dir).assist
        records.settle(self.ctx.state_dir, feature="report_quip", harness="claude", model=chosen.model,
                       code="model_unavailable", ms=2100, now=t0)
        records.settle(self.ctx.state_dir, feature="reply_polish", harness="claude", model=chosen.model,
                       code="timeout", ms=60500, now=t0 + 10)
        assist.forget()

        with mock.patch("covey.app.web.web_settings.time.time", return_value=t0 + 60), \
                mock.patch("covey.app.assist.time.time", return_value=t0 + 60):
            self.web.assist_seen = None
            stamps_active = self.web.stamps()
            recent_active = {r["feature"]: r for r in self.snap()["config"]["assist"]["recent"]}
        self.assertEqual(recent_active["report_quip"]["attention"], "error")
        self.assertEqual(recent_active["report_quip"]["current_gate"]["kind"], "broken")
        self.assertEqual(recent_active["report_quip"]["last_result"]["code"], "model_unavailable")

        # After BREAK_SECONDS + HARD_ERROR_SECONDS pass with no writes to assist-state.json, assist_stamp changes
        # and report_quip transitions to stale while reply_polish stays notice.
        t_later = t0 + records.HARD_ERROR_SECONDS + 120
        with mock.patch("covey.app.web.web_settings.time.time", return_value=t_later), \
                mock.patch("covey.app.assist.time.time", return_value=t_later):
            stamps_expired = self.web.stamps()
            recent_expired = {r["feature"]: r for r in self.snap()["config"]["assist"]["recent"]}
        self.assertNotEqual(stamps_expired, stamps_active)
        self.assertEqual(recent_expired["report_quip"]["attention"], "stale")
        self.assertEqual(recent_expired["report_quip"]["current_gate"]["kind"], "none")
        self.assertEqual(recent_expired["reply_polish"]["attention"], "notice")

    def test_a_row_changed_on_the_page_is_the_cards_change_and_shows_on_both(self):
        state, words = self.op(what="row", kind=cards.TOPIC_HARNESS, option="codex")
        self.assertEqual((state, words), ("done", "已保存：之后新开的话题照这个来。"))
        self.assertEqual(settings.load(self.ctx.state_dir).topic_defaults.harness, "codex")
        self.assertEqual(self.row("topic", cards.TOPIC_HARNESS)["current"], "codex")
        state, words = self.op(what="row", kind=cards.COMPACT, option="100000")
        self.assertEqual((state, words), ("done", "已保存：管家下一轮起照这个来。"))
        self.assertEqual(settings.load(self.ctx.state_dir).compact_tokens, 100000)
        # Changed on the card: the page's next snapshot says it.
        settings.update(self.ctx.state_dir, compact_tokens=300000)
        self.assertEqual(self.row("main", cards.COMPACT)["current"], "300000")

    def test_the_subagents_row_is_pushed_only_while_a_default_role_runs_on_claude_code(self):
        """T1001: with the butler and the new topics on Codex 配置 has no 子 Agent row and no line under it."""
        self.assertEqual([r["key"] for r in self.snap()["config"]["more"]], ["subagent"])
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_HARNESS, option="codex")[0], "done")
        self.assertEqual([r["key"] for r in self.snap()["config"]["more"]], ["subagent"])  # The butler is on Claude Code.
        settings.update(self.ctx.state_dir, harness="codex")
        config = self.snap()["config"]
        self.assertEqual((config["more"], config["more_note"]), ([], ""))
        settings.update(self.ctx.state_dir, harness="")  # Claude Code again.
        self.assertEqual(self.snap()["config"]["more_note"], cards.SUBAGENT_NOTE)

    def test_a_harness_pick_on_the_page_draws_at_once_what_its_save_will(self):
        """T1001: a Harness pick on the page waited seconds for its save and the push (the push waited on the slowest part). 模型 now
        comes with ``next``: for 新话题, 管家 and 辅助模型 every other Harness's rows, worked out by the click handling a save goes
        through, nothing written; saving each gives exactly those rows."""
        path = settings.path(self.ctx.state_dir)
        settings.update(self.ctx.state_dir, compact_tokens=300000)
        original = path.read_bytes()
        data = self.snap()["config"]
        ahead = data["next"]
        self.assertEqual(sorted(ahead), ["assist", "backup", "main", "topic"])
        self.assertEqual(path.read_bytes(), original)  # Nothing written to work them out.
        kinds = {"topic": cards.TOPIC_HARNESS, "main": cards.HARNESS, "backup": cards.BACKUP_HARNESS, "assist": cards.ASSIST}
        checked = 0
        for section, picks in ahead.items():
            current = next(r for r in data[section]["rows"] if r["kind"] == kinds[section])["current"]
            self.assertNotIn(current, picks)  # Picking the one it is changes nothing.
            for option, rows in picks.items():
                checked += 1
                with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
                    state, words = self.ops.run({"kind": "settings", "op_id": f"pick{checked}",
                                                 "payload": {"what": "row", "kind": kinds[section], "option": option}})
                self.assertEqual(state, "done", (section, option, words))
                self.assertEqual(self.snap()["config"][section]["rows"], rows, (section, option))
                path.write_bytes(original)
        self.assertGreaterEqual(checked, 3)

    def test_the_push_before_an_ack_waits_only_for_the_parts_the_change_shows_in(self):
        """T1001: on the live page the push before a settings ack waited the whole 3 s for parts the change did not touch (设备,
        the chat box's model list); now it waits for the change's own parts (``parts_of``) and shows the others as last built."""
        import threading
        self.snap()
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(self.web, "repos", side_effect=lambda *args, **kwargs: gate.wait(10) and {}):
            began = time.monotonic()
            data = self.web.snapshot("dm", wait=3.0, need=web_settings.parts_of({"what": "row"}))
            took = time.monotonic() - began
        self.assertLess(took, 1.0)
        self.assertNotIn("error", data["config"])
        self.assertNotIn("error", data["repos"])  # As last built.
        gate.set()
        self.assertEqual(web_settings.parts_of({"what": "row"}), frozenset({"config"}))
        self.assertEqual(web_settings.parts_of({"what": "proxy", "op": "row"}), frozenset({"proxy"}))
        self.assertIsNone(web_settings.parts_of({"what": "something new"}))  # Not known: every part waited for, as before.
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        with mock.patch.object(sync, "push_settings", return_value=0) as push, \
                mock.patch.object(self.app.runtime.access, "owner_chat", return_value="dm"):
            sync.before_ack("settings", {"payload": {"what": "row", "kind": cards.TOPIC_HARNESS, "option": "codex"}})
        self.assertEqual(push.call_args.kwargs["need"], frozenset({"config"}))

    def test_rows_kept_to_feishu_an_option_gone_and_anyone_else_are_refused(self):
        for kind, option in ((cards.MODE, "topics"), (cards.MODE, "agent"), (cards.ENABLE, "on")):  # Retired (T946).
            self.assertEqual(self.op(what="row", kind=kind, option=option, confirm=True), ("failed", cards.MODE_RETIRED))
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_HARNESS, option="nowhere"), ("failed", web_settings.GONE))
        for kind in WORKSPACE_KINDS:  # Offline: the rows are gone from the page (app/card_actions.py).
            self.assertEqual(self.op(what="row", kind=kind, option="worktree"), ("failed", WORKSPACE_RETIRED))
        self.assertEqual(self.op(operator="ou_other", what="row", kind=cards.TOPIC_HARNESS, option="codex"),
                         ("failed", web_settings.OWNER_ONLY))
        self.assertEqual(self.op(what="nope", kind=cards.TOPIC_HARNESS), ("failed", "不认识的设置改动"))
        self.assertFalse(settings.path(self.ctx.state_dir).exists())  # Nothing written.
        self.assertEqual(settings.load(self.ctx.state_dir).topic_defaults.harness, "")
        self.assertEqual(settings.load(self.ctx.state_dir).topic_defaults.run_mode, "direct")
        switch_on(self, "0")  # COVEY_BUTLER=0: the butler's rows count for nothing, the page has no 管家.
        self.assertEqual(self.op(what="row", kind=cards.COMPACT, option="0")[0], "failed")
        self.assertNotIn("main", self.snap()["config"])

    def test_a_workspaces_use_and_the_retired_untrust_and_redaction_changes(self):
        self.assertEqual(self.op(what="note", workspace="docs", note="  文档 和 手册 "), ("done", "已保存。"))
        self.assertEqual(settings.load(self.ctx.state_dir).note("docs"), "文档 和 手册")
        self.assertEqual(next(w for w in self.snap()["workspace"]["items"] if w["name"] == "docs")["note"], "文档 和 手册")
        self.assertEqual(self.op(what="note", workspace="docs", note=""), ("done", "已保存。"))
        self.assertEqual(settings.load(self.ctx.state_dir).note("docs"), "")
        self.assertEqual(self.op(what="note", workspace="elsewhere", note="x"), ("failed", "没有这个工作区"))
        self.assertEqual(self.op(what="untrust", key="project|edit"), ("failed", "记住的工作区已下线：管家开的话题一律直接开工"))
        # 敏感词脱敏 was taken out (T947): its two changes and its rows, from a page drawn before, are refused and change nothing.
        before = settings.path(self.ctx.state_dir).read_bytes() if settings.path(self.ctx.state_dir).exists() else b""
        retired = ("failed", web_settings.REDACTION_RETIRED)
        self.assertEqual(self.op(what="redaction", name="restore", on=False), retired)
        self.assertEqual(self.op(what="terms", add=["Fine term"], remove=[]), retired)
        self.assertEqual(self.op(what="terms", add="Fine term", remove=[]), retired)
        for kind in ("bridge_main_redaction", "bridge_main_topic_redaction"):
            self.assertEqual(self.op(what="row", kind=kind, option="on"), retired)
        self.assertEqual(self.op(operator="ou_other", what="terms", add=["Fine term"], remove=[]),
                         ("failed", web_settings.OWNER_ONLY))
        after = settings.path(self.ctx.state_dir).read_bytes() if settings.path(self.ctx.state_dir).exists() else b""
        self.assertEqual(before, after)

    def test_an_older_pages_group_and_free_changes_are_refused(self):
        """The 群聊 page and its 停用 / 启用 and 免@ are gone (T987): a page drawn before sends them, each is told so."""
        chat = "oc_group0123456789"
        group_records.save_group(self.ctx.state_dir, chat, lambda record: {**record, "chat_id": chat, "active": True, "external": False})
        retired = ("failed", GROUPS_RETIRED)
        self.assertEqual(self.op(what="group", group="0123456789abcdef", on=False), retired)
        self.assertEqual(self.op(what="free", group="0123456789abcdef", mode="owner"), retired)
        self.assertTrue(self.app.runtime.access.group(chat).get("active"))  # Nothing changed.
        self.assertNotIn("groups", self.snap())

    def test_the_push_sends_the_item_once_and_again_after_a_change(self):
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
            first = sync.settings_items("dm", 0.0, False)
            self.assertEqual([(i["type"], i["key"]) for i in first], [("settings", "settings")])
            self.assertEqual(sync.settings_items("dm", 1.0, False), [])  # Nothing changed, no full look.
            settings.update(self.ctx.state_dir, compact_tokens=0)  # The card wrote main-thread.json.
            again = sync.settings_items("dm", 2.0, False)
            self.assertNotEqual(again[0]["rev"], first[0]["rev"])
            self.assertEqual(sync.settings_items("dm", 3.0, True)[0]["rev"], again[0]["rev"])  # A full look: the same rev.

    def test_a_change_from_the_page_is_pushed_before_its_ack_and_one_on_the_card_within_a_second(self):
        """2026-11-19 T554 on the live page: the push thread's full look took minutes, so the page's own change came back 3 min 40 s later
        and a second click on the old option did nothing. The inbox thread posts the settings itself, before the ack."""
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        calls, outbox = [], [{"seq": 1, "op_id": "op-1", "kind": "settings", "topic_key": "", "project_key": "",
                              "payload": {"what": "row", "kind": cards.TOPIC_HARNESS, "option": "codex"}}]

        def request(method, path, body=None):
            calls.append((path.split("?")[0], body))
            return {"items": outbox} if path.startswith("/sync/inbox") else {"ok": True}

        sync.client.request = request
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            sync.inbox_once()
            paths = [path for path, _ in calls]
            self.assertEqual(paths, ["/sync/inbox", "/sync/upsert", "/sync/ack"])
            pushed, = calls[1][1]["items"]
            harness, = [r for r in pushed["data"]["config"]["topic"]["rows"] if r["kind"] == cards.TOPIC_HARNESS]
            self.assertEqual(harness["current"], "codex")
            outbox.clear()
            calls.clear()
            sync.inbox_once()  # Nothing changed: no post.
            self.assertEqual([path for path, _ in calls], ["/sync/inbox"])
            settings.update(self.ctx.state_dir, subagents="same")  # The card wrote main-thread.json.
            sync.inbox_once()  # An empty poll reads no file now (T673: the inbox stuck 60 s on these stats).
            self.assertEqual([path for path, _ in calls], ["/sync/inbox", "/sync/inbox"])
            sync.last_full = time.time()  # No pass due: the pass thread's step looks at the settings' files alone.
            sync.pass_once()
            # The settings item, alone in its request (a row of 配置 before had the pass look at the tidy list and the 记忆 tab
            # again too, T1083: they no longer go before the ack).
            pushed = [[each["key"] for each in body["items"]] for path, body in calls[2:] if path == "/sync/upsert"]
            self.assertIn([web_sync.SETTINGS_KEY], pushed)

    # -- T554 second round (2026-11-19): what the page could only look at -------------------------------------------------------


    def test_a_settings_file_that_cannot_be_read_now_is_not_reset_and_the_page_says_so(self):
        """W1-F (RT-6): read as {} a moment, the write of one row put the defaults over every other setting."""
        settings.update(self.ctx.state_dir, compact_tokens=0)
        path = settings.path(self.ctx.state_dir)
        body = path.read_bytes()
        path.write_bytes(body[: len(body) // 2])
        torn = path.read_bytes()
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_HARNESS, option="codex"), ("failed", settings.UNREADABLE))
        self.assertEqual(path.read_bytes(), torn)
        path.write_bytes(body)
        self.assertEqual(self.op(what="row", kind=cards.TOPIC_HARNESS, option="codex")[0], "done")
        self.assertEqual(settings.load(self.ctx.state_dir).compact_tokens, 0)

    def test_workspaces_added_by_path_removed_and_pruned_as_on_the_card(self):
        extra = self.root / "extra"
        extra.mkdir()
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "已添加工作区 extra"))
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "该目录已在列表中：extra"))
        self.assertEqual(self.op(what="workspace_add", path=str(self.root / "nowhere"))[0], "failed")
        self.assertEqual(self.op(what="workspace_add", path="relative/dir")[0], "failed")
        data = self.snap()["workspace"]
        self.assertEqual(data["missing"], 1)  # "gone"
        self.assertFalse(next(w for w in data["items"] if w["name"] == "project")["removable"])  # The default.
        self.assertEqual(self.op(what="workspace_remove", workspace="project")[0], "failed")
        self.assertEqual(self.op(what="workspace_remove", workspace="extra"), ("done", "已从列表移除 extra，磁盘目录未删除"))
        self.assertTrue(extra.is_dir())
        self.assertEqual(self.op(what="workspace_prune"), ("done", "已从列表移除 1 项，磁盘目录未删除"))
        self.assertEqual(sorted(w["name"] for w in self.snap()["workspace"]["items"]), ["docs", "project"])

    # -- 仓库 (data contract v43): the repository map, its changes and the worktrees ----------------------------------------------

    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)

    def make_repo(self, path):
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main", cwd=path)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=path)
        return path

    def worktrees_root(self):
        root = self.root / "wt-root"
        root.mkdir(exist_ok=True)
        patcher = mock.patch.object(worktrees, "worktree_root", return_value=root)
        patcher.start()
        self.addCleanup(patcher.stop)
        return root

    def repos_file(self):
        return repomap.path(self.ctx.state_dir)

    def test_before_the_map_the_home_by_another_name_and_a_plain_directory_are_no_repositories(self):
        """T870 Wave 3.5 (P1-10, CUA C14): the old list had the home under a link's name and directories topics once ran in."""
        self.worktrees_root()
        plain = self.root / "plain-dir"
        plain.mkdir()
        link = self.root / "home-link"
        link.symlink_to(self.work)
        write_json(config_path(self.ctx.state_dir), {"default": "project", "workspaces": {
            "project": str(self.work), "docs": str(self.root), "plain": str(plain), "again": str(link),
            "gone": str(self.root / "nope")}})
        self.assertEqual([i["name"] for i in self.snap()["repos"]["items"]], ["docs", "gone"])

    def test_the_repos_page_is_the_old_list_read_only_until_the_first_change(self):
        self.worktrees_root()
        page = self.snap()["repos"]
        self.assertEqual(sorted(page), ["devices", "home", "items", "worktrees"])
        self.assertEqual(page["devices"], [])  # Devices off: paths of this machine only.
        self.assertEqual(page["home"], {"tail": web_settings.tail(str(self.work), web_settings.PATH_SIZE)})
        self.assertEqual([i["name"] for i in page["items"]], ["docs", "gone"])  # The home itself is no repository.
        docs = page["items"][0]
        self.assertEqual(sorted(docs), ["branch", "device", "kind", "live_topics", "name", "note", "rules", "status", "tail", "write_mode"])
        self.assertEqual((docs["kind"], docs["device"]), ("git", ""))
        self.assertEqual((docs["status"], docs["write_mode"], docs["note"], docs["live_topics"], docs["rules"]),
                         ("active", "inplace", "", 0, ["AGENTS.md"]))
        self.assertEqual(page["worktrees"], {"total": 0, "prunable": []})
        self.assertFalse(self.repos_file().exists())  # Reading writes nothing.
        before = config_path(self.ctx.state_dir).read_text()
        self.assertEqual(self.op(what="note", workspace="docs", note="文档"), ("done", "已保存。"))  # The butler's 用途 shows on the view.
        self.assertEqual(next(i for i in self.snap()["repos"]["items"] if i["name"] == "docs")["note"], "文档")
        self.assertFalse(self.repos_file().exists())
        self.assertEqual(config_path(self.ctx.state_dir).read_text(), before)

    def test_repos_set_changes_what_is_given_and_the_first_change_makes_the_file(self):
        self.worktrees_root()
        self.assertEqual(self.op(what="repos_set", name="docs", note="  文档\n手册 ", status="readonly", write_mode="worktree"),
                         ("done", "已改 docs：用途、状态、写入方式"))
        found = {repo.name: repo for repo in repomap.read(self.ctx.state_dir)}
        self.assertEqual(sorted(found), ["docs", "gone"])  # The old list's repositories came along.
        self.assertEqual((found["docs"].note, found["docs"].status, found["docs"].write_mode, found["docs"].added_by),
                         ("文档 手册", "readonly", "worktree", "migrate"))
        self.assertEqual((found["gone"].status, found["gone"].write_mode), ("active", "inplace"))
        docs = next(i for i in self.snap()["repos"]["items"] if i["name"] == "docs")
        self.assertEqual((docs["status"], docs["write_mode"], docs["note"]), ("readonly", "worktree", "文档 手册"))
        self.assertEqual(self.op(what="repos_set", name="docs", status="frozen"), ("done", "已改 docs：状态"))
        for payload, why in (({"name": "nope", "note": "x"}, "没有叫 nope 的常用路径"), ({"name": "docs"}, "没有要改的项"),
                             ({"name": "docs", "status": "gone"}, "状态只能选可用（active）、只读（readonly）或已冻结（frozen）"),
                             ({"name": "docs", "write_mode": "x"}, "写入方式只能选独立 worktree（worktree）或原目录（inplace）"),
                             ({"name": "docs", "note": "x" * 201}, "用途不能超过 200 字"),
                             ({"name": ""}, "请填写名称（最多 64 字）"), ({}, "请填写名称（最多 64 字）")):
            self.assertEqual(self.op(what="repos_set", **payload), ("failed", why), payload)
        self.assertEqual(self.op(operator="ou_other", what="repos_set", name="docs", note="x"), ("failed", web_settings.OWNER_ONLY))
        self.assertEqual(next(r for r in repomap.read(self.ctx.state_dir) if r.name == "docs").status, "frozen")

    def test_repos_add_takes_an_existing_absolute_directory_a_repository_or_a_plain_one_and_names_it(self):
        self.worktrees_root()
        extra = self.make_repo(self.root / "a" / "extra")
        self.assertEqual(self.op(what="repos_add", path=str(extra), note="新仓库"), ("done", "已加入常用路径：extra（仓库）"))
        added = next(r for r in repomap.read(self.ctx.state_dir) if r.name == "extra")
        self.assertEqual((added.path, added.note, added.status, added.added_by, added.kind, added.device),
                         (str(extra), "新仓库", "active", "owner", "git", ""))
        self.assertEqual(self.op(what="repos_add", path=str(extra)), ("done", "这个路径已在常用路径里：extra"))
        again = self.make_repo(self.root / "b" / "extra")
        self.assertEqual(self.op(what="repos_add", path=str(again)), ("done", "已加入常用路径：extra-2（仓库）"))
        self.assertEqual(self.op(what="repos_add", path=str(self.make_repo(self.root / "c" / "other")), name="extra")[0], "failed")
        self.assertEqual(self.op(what="repos_add", path=str(self.make_repo(self.root / "d" / "other")), name="mine"),
                         ("done", "已加入常用路径：mine（仓库）"))
        plain = self.root / "plain"
        plain.mkdir()
        (plain / "README.md").write_text("怎么用这些脚本\n")
        # No .git: a 目录, written in place; its README.md is its rules when it has no AGENTS.md or CLAUDE.md (T930 5.1).
        self.assertEqual(self.op(what="repos_add", path=str(plain)), ("done", "已加入常用路径：plain（目录）"))
        found = next(r for r in repomap.read(self.ctx.state_dir) if r.name == "plain")
        self.assertEqual((found.kind, found.write_mode, found.rules, found.device), ("dir", "inplace", ("README.md",), ""))
        self.assertEqual(next(i for i in self.snap()["repos"]["items"] if i["name"] == "plain")["kind"], "dir")
        self.assertEqual(self.op(what="repos_set", name="plain", write_mode="worktree"), ("failed", "目录和设备上的路径只能原地改"))
        self.assertEqual(self.op(what="repos_add", path=str(self.root / "nowhere")), ("failed", f"目录不存在：{self.root / 'nowhere'}"))
        self.assertEqual(self.op(what="repos_add", path="relative/dir")[0], "failed")
        self.assertEqual(self.op(what="repos_add", path=str(extra), name="a/b")[0], "failed")  # No path in a name.
        # A device's path with devices off is refused before anything is asked.
        self.assertEqual(self.op(what="repos_add", path="gpu1:/srv/x"), ("failed", "还没开设备功能，暂时加不了远端路径"))
        self.assertEqual(self.op(what="repos_add", path="/srv/x", device="gpu1")[0], "failed")
        self.assertEqual(self.op(what="repos_add", path="gpu1:~/x"), ("failed", "设备上的路径要写成 设备名:/绝对路径"))
        self.assertEqual(sorted(r.name for r in repomap.read(self.ctx.state_dir)), ["docs", "extra", "extra-2", "gone", "mine", "plain"])

    def test_repos_remove_leaves_the_directory_and_keeps_what_a_newer_release_wrote(self):
        self.worktrees_root()
        write_json(self.repos_file(), {"version": 1, "exclude": ["node_modules/"], "repos": [
            {"name": "docs", "path": str(self.root), "future": {"k": 1}}, {"name": "gone", "path": str(self.root / "nope")},
            {"name": "device", "path": "gpu1:~/x"}]})
        self.assertEqual(self.op(what="repos_set", name="docs", note="n"), ("done", "已改 docs：用途"))
        raw = read_json(self.repos_file())
        self.assertEqual(raw["exclude"], ["node_modules/"])
        self.assertEqual(next(r for r in raw["repos"] if r["name"] == "docs")["future"], {"k": 1})
        self.assertIn({"name": "device", "path": "gpu1:~/x"}, raw["repos"])  # What read() passes over stays as it was.
        raw["repos"][0]["status"] = "archived"  # A newer release's status: set on the page, the page's from then on.
        write_json(self.repos_file(), raw)
        self.assertEqual(self.op(what="repos_set", name="docs", status="active"), ("done", "已改 docs：状态"))
        self.assertEqual(next(r for r in read_json(self.repos_file())["repos"] if r["name"] == "docs")["status"], "active")
        self.assertEqual(self.op(what="repos_remove", name="docs"), ("done", "已从常用路径去掉 docs，目录没有动"))
        self.assertTrue(self.root.is_dir())
        self.assertEqual(self.op(what="repos_remove", name="docs"), ("failed", "没有叫 docs 的常用路径"))
        self.assertEqual(sorted(r.name for r in repomap.read(self.ctx.state_dir)), ["gone"])
        self.assertEqual(self.op(what="repos_remove", name="")[0], "failed")

    def test_a_map_that_cannot_be_read_is_never_written_over(self):
        self.worktrees_root()
        self.repos_file().write_text("{not json")
        self.assertEqual(self.op(what="repos_set", name="docs", note="x"), ("failed", "常用路径配置读不出来，没有改动"))
        self.assertEqual(self.repos_file().read_text(), "{not json")
        self.repos_file().write_text("[1, 2]")
        self.assertEqual(self.op(what="repos_remove", name="docs"), ("failed", "常用路径配置读坏了，没有改动"))
        self.assertEqual(self.repos_file().read_text(), "[1, 2]")
        # A turn's settle leaves it too (core/repomap.py note_used), no error.
        repomap.note_used(self.ctx.state_dir, [SimpleNamespace(name="x", path="/w/x")])
        self.assertEqual(self.repos_file().read_text(), "[1, 2]")

    def test_every_change_of_the_map_is_repomaps_under_its_lock_and_renders_repos_md(self):
        """Seam W2 ↔ W1 (T870): the page's changes and the old workspace ones mirrored into the map are written by core/repomap.py
        ``update`` (its repos.json.lock, the one the turn's note_used holds) and repos.md is rendered after each."""
        self.worktrees_root()
        rendered = repomap.rendered_path(self.ctx.state_dir, self.web.context().default_workdir)
        locked = []
        real = repomap._locked

        def counted(state):
            locked.append(Path(state))
            return real(state)
        extra = self.make_repo(self.root / "r" / "extra")
        mirrored = self.make_repo(self.root / "m" / "mirrored")
        with mock.patch.object(repomap, "_locked", side_effect=counted):
            self.assertEqual(self.op(what="repos_set", name="docs", note="文档"), ("done", "已改 docs：用途"))
            self.assertIn("| docs | `" + str(self.root) + "` | 本机 | 仓库 | 文档 |", rendered.read_text())
            self.assertEqual(self.op(what="repos_add", path=str(extra)), ("done", "已加入常用路径：extra（仓库）"))
            self.assertIn("| extra |", rendered.read_text())
            self.assertEqual(self.op(what="repos_remove", name="extra")[0], "done")
            self.assertNotIn("| extra |", rendered.read_text())
            self.assertEqual(self.op(what="workspace_add", path=str(mirrored))[0], "done")
            self.assertIn("| mirrored |", rendered.read_text())
            self.assertEqual(self.op(what="workspace_remove", workspace="mirrored")[0], "done")
            self.assertNotIn("| mirrored |", rendered.read_text())
        self.assertEqual(locked, [self.ctx.state_dir] * 5)
        self.assertTrue((self.ctx.state_dir / "repos.json.lock").exists())
        self.assertFalse((self.ctx.state_dir / ".locks" / "repos.json.lock").exists())  # No second lock of the same file.

    def test_a_topic_running_in_a_repository_is_counted_and_one_elsewhere_is_not(self):
        self.worktrees_root()
        upsert_job_record(self.ctx.state_dir, "k1", status="running", topic_id="t1", workdir=str(self.root / "sub"))
        upsert_job_record(self.ctx.state_dir, "k2", status="running", topic_id="t2", workdir=str(self.root))
        upsert_job_record(self.ctx.state_dir, "k3", status="running", topic_id="t2", workdir=str(self.root))
        upsert_job_record(self.ctx.state_dir, "k4", status="done", topic_id="t3", workdir=str(self.root))
        upsert_job_record(self.ctx.state_dir, "k5", status="running", topic_id="t4", workdir="/elsewhere/project")
        items = {i["name"]: i for i in self.snap()["repos"]["items"]}
        self.assertEqual((items["docs"]["live_topics"], items["gone"]["live_topics"]), (2, 0))

    def make_worktree(self, root, rel, repo):
        """A real worktree of ``repo`` at ``root/rel`` (the main repository is made once, under the test's root)."""
        main = self.root / "mains" / repo
        if not main.exists():
            self.make_repo(main)
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"topic/{rel.replace('/', '-')}", str(target), cwd=main)
        return target

    def make_topic(self, topic_id, number, status, ago=0):
        """A topic with one job of ``status``, last changed ``ago`` seconds back."""
        write_json(self.ctx.state_dir / "topics" / topic_id / "topic.json", {"chat_id": "oc_dm", "topic_number": number})
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
        with mock.patch("covey.core.jobs.utc_now_iso", return_value=stamp):
            upsert_job_record(self.ctx.state_dir, "job-" + topic_id[:8], status=status, topic_id=topic_id)

    def test_the_worktree_list_offers_only_those_whose_topic_ended_over_a_day_ago(self):
        root = self.worktrees_root()
        (self.ctx.state_dir / "topics").mkdir(parents=True, exist_ok=True)
        old = self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_worktree(root, "T13-bbbb2222/covey", "covey")  # Its topic still runs.
        self.make_worktree(root, "T14-cccc3333/covey", "covey")  # No topic by that id: not told.
        legacy = self.make_worktree(root, "covey-20261120-101010-dddd4444", "covey")
        self.make_topic("aaaa1111-1", 12, "done")
        self.make_topic("bbbb2222-2", 13, "running")
        self.make_topic("dddd4444-3", 9, "failed")
        (root / "stray").mkdir()  # Not a worktree, not counted.
        (root / "T99-eeee5555").mkdir()  # A new-layout directory with nothing in it.
        now = time.time()
        page = self.web.snapshot("dm", now=now)["repos"]["worktrees"]
        self.assertEqual((page["total"], page["prunable"]), (4, []))  # Ended just now: not yet a day.
        page = self.web.snapshot("dm", now=now + 2 * 86400 + 60)["repos"]["worktrees"]
        self.assertEqual(page["total"], 4)
        found = {w["tail"]: w for w in page["prunable"]}
        self.assertEqual(sorted(found), ["T12-aaaa1111/covey", "covey-20261120-101010-dddd4444"])
        first = found["T12-aaaa1111/covey"]
        self.assertEqual((first["repo"], first["branch"], first["topic_number"]), ("covey", "topic/T12-aaaa1111-covey", 12))
        self.assertAlmostEqual(first["ended_at"], now, delta=60)
        self.assertEqual(found["covey-20261120-101010-dddd4444"]["topic_number"], 9)
        self.assertTrue(old.is_dir() and legacy.is_dir())  # Listing removes nothing.

    def test_worktrees_prune_removes_only_those_named_and_only_clean_worktrees_under_the_root(self):
        root = self.worktrees_root()
        clean = self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        dirty = self.make_worktree(root, "T13-bbbb2222/covey", "covey")
        (dirty / "work.txt").write_text("unsaved")
        by_tail = self.make_worktree(root, "T14-cccc3333/covey", "covey")
        for topic, number in (("aaaa1111-1", 12), ("bbbb2222-2", 13), ("cccc3333-3", 14), ("dddd4444-4", 15)):
            self.make_topic(topic, number, "done", ago=2 * 86400)
        not_named = self.make_worktree(root, "T15-dddd4444/covey", "covey")
        outside = self.make_worktree(self.root / "elsewhere", "T16-eeee5555/covey", "covey")
        own_git = self.make_repo(root / "plain-repo")  # Under the root, but a repository: its .git is a directory.
        link = root / "link"
        link.symlink_to(not_named.parent)
        state, words = self.op(what="worktrees_prune", paths=[str(clean), str(dirty), "T14-cccc3333/covey", str(outside),
                                                               str(own_git), str(link), "../x", str(root / "T99-zzzz0000/covey")])
        self.assertEqual(state, "done")
        lines = words.splitlines()
        self.assertEqual(lines[0], "要删 8 个 worktree，删掉 2 个：")
        self.assertTrue("：已删除" in lines[1] and "T12-aaaa1111/covey" in lines[1])  # 已删除（…） says what it could not look at.
        self.assertIn("有未提交的改动或被锁住，没删", lines[2])
        self.assertIn("：已删除", lines[3])
        self.assertTrue(all("不在 worktree 目录下" in line for line in (lines[4], lines[7])))
        self.assertIn("不是 git worktree", lines[5])
        self.assertIn("路径是个链接", lines[6])
        self.assertIn("不是 git worktree", lines[8])
        self.assertFalse(clean.exists() or by_tail.exists())
        for kept in (dirty, not_named, outside, own_git):  # Not named, refused or outside: untouched.
            self.assertTrue(kept.exists(), kept)
        self.assertTrue((dirty / "work.txt").exists())
        self.assertTrue(link.is_symlink() and (not_named / ".git").is_file())
        branches = subprocess.run(["git", "branch", "--list"], cwd=self.root / "mains" / "covey", capture_output=True, text=True).stdout
        self.assertIn("topic/T12-aaaa1111-covey", branches)  # The branch is the owner's: only the directory goes.

    def test_worktrees_prune_reads_each_again_and_skips_one_a_topic_uses_again(self):
        """清理 from a page drawn before: each worktree it listed is read again at the click, under the lock core/repomap.py
        worktree_for takes to use it again. One whose topic runs again, one a running job works in, one whose topic has a
        background command running or a revisit pending, one a process is in and one a topic holds the lock of are skipped with
        why and never handed to git; only the one that still may go is removed."""
        root = self.worktrees_root()
        state = self.ctx.state_dir
        names = {12: "aaaa1111", 13: "bbbb2222", 14: "cccc3333", 15: "dddd4444", 16: "eeee5555", 17: "ffff6666", 18: "abab7777"}
        trees = {n: self.make_worktree(root, f"T{n}-{id8}/covey", "covey") for n, id8 in names.items()}
        for n, id8 in names.items():
            self.make_topic(f"{id8}-{n}", n, "done", ago=2 * 86400)
        listed = [w["tail"] for w in self.snap()["repos"]["worktrees"]["prunable"]]
        self.assertEqual(len(listed), 7)  # What the page showed; then, before 清理:
        upsert_job_record(state, "again-12", status="running", topic_id="aaaa1111-12")  # The topic runs again.
        upsert_job_record(state, "other-13", status="running", topic_id="9999aaaa-1", workdir=str(trees[13] / "sub"))
        running = bg.BgCommand(id=bg.new_id(), kind=bg.KIND_MANAGED, label="x", command=("sleep",), command_text="sleep", cwd="/", log_path="",
                               task_dir="/", pid=1, start_ticks="1", boot_id="b", pgid=1, started_at=time.time())
        bg.change_topic_record(state, "cccc3333-14", lambda _: bg.TopicBgRecord("cccc3333-14", "oc_dm", (running,)))
        write_json(revisits.path(state, "dddd4444-15"), {"topic_id": "dddd4444-15", "state": "pending"})
        inside = subprocess.Popen(["sleep", "60"], cwd=trees[16])  # A shell left in it.
        self.addCleanup(inside.wait)
        self.addCleanup(inside.kill)
        lock = repomap.worktree_lock(trees[17], topic_repos.repo_of(str(trees[17])))  # worktree_for's, using it again.
        lock.parent.mkdir(exist_ok=True)
        with mock.patch.object(worktrees, "remove_worktree", wraps=worktrees.remove_worktree) as removing, file_lock(lock):
            state_word, words = self.op(what="worktrees_prune", paths=listed)
        self.assertEqual(state_word, "done")
        lines = dict(line.split("：", 1) for line in words.splitlines()[1:])
        said = {n: next(why for path, why in lines.items() if f"T{n}-" in path) for n in names}
        self.assertEqual({**said, 18: said[18][:3]}, {12: "跳过，话题还有任务没结束", 13: "跳过，有任务正在这个目录里跑",
                                                      14: "跳过，话题还有后台命令在跑", 15: "跳过，话题约了到点回来看",
                                                      16: "跳过，有进程正在这个目录里", 17: "跳过，有话题正在用它", 18: "已删除"})
        removing.assert_called_once_with(trees[18])
        self.assertTrue(all(trees[n].is_dir() for n in range(12, 18)))
        self.assertFalse(trees[18].exists())

    def test_a_scan_that_hangs_is_one_thread_and_the_page_says_it_is_reading_or_old(self):
        """A network disk that hangs the scan: pages asked for while it runs join it, never a second thread; before any
        complete scan they say ``reading`` (not an empty list taken for a full one), after one the last complete scan marked
        ``stale``; once the disk answers, the page is the new scan."""
        root = self.worktrees_root()
        self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        hang, real = threading.Event(), os.scandir

        def scandir(path):
            if Path(path) == root:
                hang.wait(10)
            return real(path)

        def scanning():
            return [t for t in threading.enumerate() if t.name == "worktree-scan" and t.is_alive()]
        self.addCleanup(hang.set)
        now = time.time()
        with mock.patch.object(worktrees, "WORKTREE_SECONDS", 0.2), mock.patch("os.scandir", side_effect=scandir):
            for step in range(3):
                page = self.web.worktree_view(self.ctx.state_dir, now + step * (web_settings.WORKTREE_CACHE + 1))
                self.assertEqual(page, {"total": 0, "prunable": [], "reading": True})
                self.assertEqual(len(scanning()), 1)
            hang.set()
            for _ in range(300):
                if not scanning():
                    break
                time.sleep(0.01)
            later = now + 10 * web_settings.WORKTREE_CACHE
            self.assertEqual(self.web.worktree_view(self.ctx.state_dir, later)["total"], 1)
            hang.clear()
            page = self.web.worktree_view(self.ctx.state_dir, later + web_settings.WORKTREE_CACHE + 1)
            self.assertEqual((page["total"], page["stale"]), (1, True))
            self.assertLessEqual(page["scanned_at"], time.time())
            self.assertEqual(len(scanning()), 1)
            hang.set()

    def known_worktree(self, rel, topic_id, number):
        """A real worktree at ``rel`` under the test's worktree root whose topic ended two days ago and whose record names it,
        as repomap.use takes it up again (core/paths.py's worktree_root is the test's too, so one made again lands there)."""
        root = self.worktrees_root()
        patcher = mock.patch("covey.core.paths.worktree_root", return_value=root)
        patcher.start()
        self.addCleanup(patcher.stop)
        tree = self.make_worktree(root, rel, "covey")
        self.make_topic(topic_id, number, "done", ago=2 * 86400)
        main = self.root / "mains" / "covey"
        repomap.write(self.ctx.state_dir, [repomap.Repo("covey", str(main))])
        meta = self.ctx.state_dir / "topics" / topic_id / "topic.json"
        write_json(meta, {**read_json(meta), "repos": [{"name": "covey", "path": str(main), "mode": "write", "worktree": str(tree),
                                                        "branch": worktrees.worktree_branch(tree)}]})
        return tree

    def test_a_worktree_taken_up_again_while_it_is_cleaned_is_made_again_and_one_taken_up_first_stays(self):
        """清理 from an old page against a topic taking its worktree up again, both layouts, real git. Cleaned first:
        the topic waits for the cleaning's lock, finds it gone and gets one made again, never a path that no longer is.
        Taken up first: the cleaning finds the lock held and skips it."""
        state = self.ctx.state_dir
        for rel, topic, number in (("T12-aaaa1111/covey", "aaaa1111-12", 12), ("covey-20261120-101010-bbbb2222", "bbbb2222-13", 13)):
            with self.subTest(rel=rel, first="cleaning"):
                tree = self.known_worktree(rel, topic, number)
                inside, go, receipts, taken = threading.Event(), threading.Event(), [], []
                git = worktrees.remove_worktree

                def removing(target, git=git, inside=inside, go=go):
                    inside.set()
                    self.assertTrue(go.wait(10))
                    return git(target)

                with mock.patch.object(worktrees, "remove_worktree", side_effect=removing):
                    cleaning = threading.Thread(target=lambda: receipts.append(self.op(what="worktrees_prune", paths=[rel])))
                    cleaning.start()
                    self.assertTrue(inside.wait(10))  # Read again and found free; git is about to remove it.
                    upsert_job_record(state, f"again-{number}", status="running", topic_id=topic, workdir=str(tree))
                    taking = threading.Thread(target=lambda: taken.append(repomap.use({"state": state, "topic": topic}, "covey",
                                                                                      write=True)))
                    taking.start()
                    taking.join(0.5)
                    self.assertTrue(taking.is_alive())  # It waits for the cleaning's lock.
                    go.set()
                    cleaning.join(20)
                    taking.join(60)
                self.assertEqual(receipts[0][0], "done")
                self.assertIn("：已删除", receipts[0][1])
                made = Path(taken[0]["worktree"])
                self.assertTrue(taken[0]["created"] and (made / ".git").is_file(), taken[0])
                self.assertEqual(made, topic_repos.topic_worktrees(number, topic, worktrees.worktree_root()) / "covey")

        for rel, topic, number in (("T14-cccc3333/covey", "cccc3333-14", 14), ("covey-20261120-101010-dddd4444", "dddd4444-15", 15)):
            with self.subTest(rel=rel, first="taking up"):
                tree = self.known_worktree(rel, topic, number)
                holding, release, taken = threading.Event(), threading.Event(), []
                oid = repomap._oid

                def reading(path, *args, oid=oid, holding=holding, release=release):
                    if not holding.is_set():  # Under the lock it takes the worktree up under.
                        holding.set()
                        self.assertTrue(release.wait(10))
                    return oid(path, *args)

                with mock.patch.object(repomap, "_oid", side_effect=reading):
                    taking = threading.Thread(target=lambda: taken.append(repomap.use({"state": state, "topic": topic}, "covey",
                                                                                      write=True)))
                    taking.start()
                    self.assertTrue(holding.wait(10))
                    try:
                        state_word, words = self.op(what="worktrees_prune", paths=[rel])
                    finally:
                        release.set()
                        taking.join(30)
                self.assertEqual((state_word, words.splitlines()[-1].split("：", 1)[1]), ("failed", "跳过，有话题正在用它"))
                self.assertEqual((taken[0]["worktree"], taken[0]["created"]), (str(tree), False))
                self.assertTrue((tree / ".git").is_file())

    def test_a_worktree_made_again_is_on_the_branch_it_had_when_cleaned_with_what_was_committed_there(self):
        """A cleaned worktree taken up again is made on the branch it had checked out (noted beside its lock as it was
        cleaned), what was committed there checked out with its files: an old layout's, one named other than the topic's, one
        renamed after its record was written (taken up in place, the branch it has now is said). From main only when that
        branch is gone and the commit noted is in main (merged, then deleted)."""
        state = self.ctx.state_dir
        for rel, topic, number in (("T12-aaaa1111/covey", "aaaa1111-12", 12), ("covey-20261120-101010-bbbb2222", "bbbb2222-13", 13)):
            with self.subTest(rel=rel):
                tree = self.known_worktree(rel, topic, number)
                (tree / "kept.txt").write_text("话题的改动\n")
                self.git("add", "kept.txt", cwd=tree)
                self.git("commit", "-q", "-m", "话题的提交", cwd=tree)
                branch, head = worktrees.worktree_branch(tree), repomap._oid(tree)
                self.assertNotEqual(branch, topic_repos.branch_name(number, topic))
                self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
                made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
                again = Path(made["worktree"])
                self.assertEqual((made["created"], made["branch"], made["base_oid"]), (True, branch, head))
                self.assertEqual((worktrees.worktree_branch(again), repomap._oid(again)), (branch, head))
                self.assertEqual((again / "kept.txt").read_text(), "话题的改动\n")

        main, rel, topic = self.root / "mains" / "covey", "T14-cccc3333/covey", "cccc3333-14"
        tree, default = self.known_worktree(rel, topic, 14), topic_repos.branch_name(14, topic)
        self.git("branch", "-m", default, cwd=tree)
        meta = state / "topics" / topic / "topic.json"
        write_json(meta, {**read_json(meta), "repos": [{**read_json(meta)["repos"][0], "branch": default}]})
        (tree / "draft.txt").write_text("没合进主干的改动\n")
        self.git("add", "draft.txt", cwd=tree)
        self.git("commit", "-q", "-m", "独有文件", cwd=tree)
        self.git("branch", "-m", "feature/unfinished", cwd=tree)
        head = repomap._oid(tree)
        self.assertEqual(repomap.use({"state": state, "topic": topic}, "covey", write=True)["branch"], "feature/unfinished")
        self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
        made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["created"], made["branch"], repomap._oid(tree)), (True, "feature/unfinished", head))
        self.assertEqual((tree / "draft.txt").read_text(), "没合进主干的改动\n")

        rel, topic = "T15-dddd4444/covey", "dddd4444-15"
        tree = self.known_worktree(rel, topic, 15)
        (tree / "merged.txt").write_text("已合进主干\n")
        self.git("add", "merged.txt", cwd=tree)
        self.git("commit", "-q", "-m", "合进主干的提交", cwd=tree)
        branch = worktrees.worktree_branch(tree)
        self.git("merge", "-q", "--ff-only", branch, cwd=main)
        self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
        self.git("branch", "-D", branch, cwd=main)
        made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["created"], made["branch"], repomap._oid(tree)),
                         (True, topic_repos.branch_name(15, topic), repomap._oid(main)))
        self.assertEqual((tree / "merged.txt").read_text(), "已合进主干\n")

    def test_a_worktree_whose_branch_cannot_be_told_is_not_made_again_from_main(self):
        """Made again from main would lose what was there, so a cleaned worktree is refused, saying why, when its branch is gone
        and its commit is not in main (noted at the cleaning), when it was removed by hand with its branch gone (nothing
        noted), or when its record names no branch; nothing is made. A worktree whose branch and commit cannot be noted is
        not removed."""
        state, main = self.ctx.state_dir, self.root / "mains" / "covey"
        cases = (("T12-aaaa1111/covey", "aaaa1111-12", 12, "prune", "这个提交也不在主干里"),
                 ("T13-bbbb2222/covey", "bbbb2222-13", 13, "hand", "确认不了原来的提交已经合进主干"),
                 ("covey-20261120-101010-cccc3333", "cccc3333-14", 14, "unnamed", "记录里没写它原来在哪个分支"))
        for rel, topic, number, how, said in cases:
            with self.subTest(how=how):
                tree = self.known_worktree(rel, topic, number)
                branch = worktrees.worktree_branch(tree)
                (tree / "lost.txt").write_text("没合进主干\n")
                self.git("add", "lost.txt", cwd=tree)
                self.git("commit", "-q", "-m", "独有文件", cwd=tree)
                if how == "unnamed":
                    meta = state / "topics" / topic / "topic.json"
                    write_json(meta, {**read_json(meta), "repos": [{**read_json(meta)["repos"][0], "branch": ""}]})
                if how == "prune":
                    self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
                else:
                    self.git("worktree", "remove", str(tree), cwd=main)
                if how != "unnamed":
                    self.git("branch", "-D", branch, cwd=main)
                with self.assertRaises(repomap.RepoError) as refused:
                    repomap.use({"state": state, "topic": topic}, "covey", write=True)
                self.assertIn(said, str(refused.exception))
                self.assertIn("没有自动重建", str(refused.exception))
                self.assertFalse((topic_repos.topic_worktrees(number, topic, worktrees.worktree_root()) / "covey").exists())

        rel = "T16-eeee5555/covey"
        tree = self.known_worktree(rel, "eeee5555-16", 16)
        lock = repomap.worktree_lock(tree, topic_repos.repo_of(str(main)))
        lock.parent.mkdir(exist_ok=True)
        lock.touch()  # Its lock is taken; only the note cannot be written beside it.
        lock.parent.chmod(0o500)
        self.addCleanup(lock.parent.chmod, 0o700)
        words = self.op(what="worktrees_prune", paths=[rel])[1]
        self.assertIn("记不下它清理前的分支和提交", words)
        self.assertTrue((tree / ".git").is_file())

    def test_a_worktree_is_not_made_again_on_a_branch_of_its_name_that_lacks_its_commit(self):
        """A cleaned worktree's branch renamed, then another branch made with its name from main, is no branch to make it
        again on: refused, naming the commit noted at the cleaning and the branch it is on now, nothing made, the note kept,
        so once the branch is set right it is made again with what was committed there. A branch moved off that commit just as
        it was checked out is taken back the same way."""
        state, main, rel, topic = self.ctx.state_dir, self.root / "mains" / "covey", "T17-ffff6666/covey", "ffff6666-17"
        tree = self.known_worktree(rel, topic, 17)
        branch, note = worktrees.worktree_branch(tree), repomap.worktree_note(tree, topic_repos.repo_of(str(main)))
        (tree / "draft.txt").write_text("没合进主干的改动\n")
        self.git("add", "draft.txt", cwd=tree)
        self.git("commit", "-q", "-m", "独有文件", cwd=tree)
        head = repomap._oid(tree)
        self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
        self.git("branch", "-m", branch, "feature/saved", cwd=main)
        self.git("branch", branch, "main", cwd=main)
        with self.assertRaises(repomap.RepoError) as refused:
            repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn(f"现在的 {branch} 里没有这个提交", str(refused.exception))
        self.assertIn(head[:12], str(refused.exception))
        self.assertIn("这个提交现在在分支 feature/saved 上", str(refused.exception))
        self.assertEqual((tree.exists(), read_json(note)["head"]), (False, head))

        made_again = repomap._branch_again

        def moved(*args):
            name = made_again(*args)
            self.git("branch", "-f", name, "main", cwd=main)  # Another command moves it before the checkout.
            return name

        self.git("branch", "-D", branch, cwd=main)
        self.git("branch", "-m", "feature/saved", branch, cwd=main)
        with mock.patch.object(repomap, "_branch_again", side_effect=moved):
            with self.assertRaises(repomap.RepoError) as refused:
                repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn(f"里没有清理时的提交 {head[:12]}", str(refused.exception))
        self.assertEqual((tree.exists(), read_json(note)["head"]), (False, head))
        listed = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=main, capture_output=True, text=True).stdout
        self.assertNotIn(str(tree), listed)

        self.git("branch", "-f", branch, head, cwd=main)
        made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["created"], made["branch"], repomap._oid(tree)), (True, branch, head))
        self.assertEqual(((tree / "draft.txt").read_text(), note.exists()), ("没合进主干的改动\n", False))

    def test_a_checkout_taken_back_keeps_what_was_written_in_it_and_is_not_handed_out_later(self):
        """A rebuild whose branch moved off the noted commit just as it was checked out is taken back only by a plain ``git
        worktree remove`` of a clean checkout: one written in, or locked, meanwhile stays with what is in it and the note,
        saying so, and is not handed out on a later turn until it has the commit. Made again from main because the noted
        commit went into main, a topic branch still on an older commit is refused before anything is checked out."""
        state, main, rel, topic = self.ctx.state_dir, self.root / "mains" / "covey", "T18-abab1818/covey", "abab1818-18"
        tree = self.known_worktree(rel, topic, 18)
        branch, note = worktrees.worktree_branch(tree), repomap.worktree_note(tree, topic_repos.repo_of(str(main)))
        (tree / "draft.txt").write_text("没合进主干的改动\n")
        self.git("add", "draft.txt", cwd=tree)
        self.git("commit", "-q", "-m", "独有文件", cwd=tree)
        head = repomap._oid(tree)
        self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
        real_git = repomap._git

        def raced(does):
            def run(args, cwd, *rest, **kw):
                adding = args[2:4] == ["worktree", "add"]
                if adding:  # Another command moves the branch just before the checkout, and writes or locks after it.
                    self.git("branch", "-f", branch, "main", cwd=main)
                result = real_git(args, cwd, *rest, **kw)
                if adding and does == "write":
                    (tree / "local.txt").write_text("还没提交\n")
                elif adding:
                    self.git("worktree", "lock", "--reason", "editing", str(tree), cwd=main)
                return result
            return run

        for does, said in (("write", "目录里已经有 1 处新内容（local.txt）"), ("lock", "git worktree remove 没成功")):
            with self.subTest(does=does):
                with mock.patch.object(repomap, "_git", side_effect=raced(does)):
                    with self.assertRaises(repomap.RepoError) as refused:
                        repomap.use({"state": state, "topic": topic}, "covey", write=True)
                self.assertIn(said, str(refused.exception))
                self.assertIn("目录留着没删", str(refused.exception))
                self.assertEqual((tree.is_dir(), read_json(note)["head"]), (True, head))
                with self.assertRaises(repomap.RepoError) as refused:
                    repomap.use({"state": state, "topic": topic}, "covey", write=True)
                self.assertIn(f"里没有清理时的提交 {head[:12]}（上次重建没走完", str(refused.exception))
                self.assertEqual((tree.is_dir(), (tree / "local.txt").exists()), (True, does == "write"))
                if does == "lock":
                    self.git("worktree", "unlock", str(tree), cwd=main)
                self.git("worktree", "remove", "--force", str(tree), cwd=main)
                self.git("branch", "-f", branch, head, cwd=main)

        self.git("merge", "-q", "--ff-only", branch, cwd=main)
        self.git("branch", "-D", branch, cwd=main)
        default = topic_repos.branch_name(18, topic)
        self.git("branch", default, "main~1", cwd=main)  # The topic's own branch, behind what went into main.
        with self.assertRaises(repomap.RepoError) as refused:
            repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn(f"已经合进主干，但话题分支 {default} 还在", str(refused.exception))
        self.assertEqual((tree.exists(), read_json(note)["head"]), (False, head))

        self.git("branch", "-f", default, "main", cwd=main)
        made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["branch"], repomap._oid(tree), note.exists()), (default, head, False))
        self.assertEqual((tree / "draft.txt").read_text(), "没合进主干的改动\n")

    def test_a_rebuild_left_half_done_is_not_cleaned_again_until_it_has_the_noted_commit(self):
        """A rebuild whose branch moved off the noted commit as it was checked out, and whose checkout was written in then
        (`` M report.md``: a tracked file, named whole), stays with the note of the first cleaning. It is not offered for
        cleaning, and cleaning it anyway skips it, saying the branch and commit noted, the note as it was; nor is it handed
        out. Switched back to that commit it is handed out, the note goes, and it may be cleaned again."""
        state, main, rel, topic = self.ctx.state_dir, self.root / "mains" / "covey", "T19-abab1919/covey", "abab1919-19"
        tree = self.known_worktree(rel, topic, 19)
        branch, note = worktrees.worktree_branch(tree), repomap.worktree_note(tree, topic_repos.repo_of(str(main)))
        (tree / "draft.txt").write_text("没合进主干的改动\n")
        self.git("add", "draft.txt", cwd=tree)
        self.git("commit", "-q", "-m", "独有文件", cwd=tree)
        (main / "report.md").write_text("主干上的报告\n")
        self.git("add", "report.md", cwd=main)
        self.git("commit", "-q", "-m", "报告", cwd=main)
        head = repomap._oid(tree)
        self.assertEqual(self.op(what="worktrees_prune", paths=[rel])[0], "done")
        real_git = repomap._git

        def raced(args, cwd, *rest, **kw):
            adding = args[2:4] == ["worktree", "add"]
            if adding:  # Another command moves the branch just before the checkout, and edits a file after it.
                self.git("branch", "-f", branch, "main", cwd=main)
            result = real_git(args, cwd, *rest, **kw)
            if adding:
                (tree / "report.md").write_text("改了一半\n")
            return result

        with mock.patch.object(repomap, "_git", side_effect=raced):
            with self.assertRaises(repomap.RepoError) as refused:
                repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn("目录里已经有 1 处新内容（report.md）", str(refused.exception))
        self.assertEqual((tree.is_dir(), read_json(note)["head"]), (True, head))

        page = worktrees.worktrees_page(state, time.time())
        self.assertEqual((page["total"], [each["tail"] for each in page["prunable"]]), (1, []))
        pruned = worktrees.prune_worktrees(state, [rel], time.time())[0]
        self.assertEqual(pruned.outcome, worktrees.SKIPPED)
        self.assertIn(f"上次按清理记录重建没走完，目录里没有清理时分支 {branch} 上的提交 {head[:12]}", pruned.why)
        self.assertEqual((tree.is_dir(), (tree / "report.md").read_text(), read_json(note)["head"]), (True, "改了一半\n", head))
        with self.assertRaises(repomap.RepoError) as refused:
            repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn(f"里没有清理时的提交 {head[:12]}（上次重建没走完", str(refused.exception))

        self.git("checkout", "-q", "--", "report.md", cwd=tree)
        self.git("reset", "-q", "--hard", head, cwd=tree)  # Its branch back on the commit noted.
        made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["created"], made["branch"], repomap._oid(tree), note.exists()), (False, branch, head, False))
        self.assertEqual((tree / "draft.txt").read_text(), "没合进主干的改动\n")
        page = worktrees.worktrees_page(state, time.time())
        self.assertEqual([each["tail"] for each in page["prunable"]], [rel])
        self.assertEqual(worktrees.prune_worktrees(state, [rel], time.time())[0].outcome, worktrees.REMOVED)
        self.assertEqual((tree.exists(), read_json(note)["head"]), (False, head))

    def test_a_topics_worktree_is_never_handed_out_for_another_clone_of_the_same_name(self):
        """``covey repo use /另一份/covey --write`` of a clone sharing the name of the one the topic's worktree is of is
        refused, saying which, before any lock (they would be two locks, and a cleaning holding the other's could remove what
        was handed out); a worktree that became another clone's while the lock was waited for is refused too."""
        state, rel, topic = self.ctx.state_dir, "T12-aaaa1111/covey", "aaaa1111-12"
        tree = self.known_worktree(rel, topic, 12)
        other = self.make_repo(self.root / "another" / "covey")
        with self.assertRaises(repomap.RepoError) as refused:
            repomap.use({"state": state, "topic": topic}, str(other), write=True)
        self.assertIn("不是同一个仓库", str(refused.exception))
        self.assertEqual(topic_repos.worktree_repo(tree), os.path.realpath(self.root / "mains" / "covey" / ".git"))

        locked = repomap._tree_locked

        @contextlib.contextmanager
        def swapped(path, failed):
            with locked(path, failed):  # What a cleaning and another clone did while this waited.
                self.git("worktree", "remove", str(tree), cwd=self.root / "mains" / "covey")
                self.git("worktree", "add", "-q", "-b", "other", str(tree), cwd=other)
                yield

        with mock.patch.object(repomap, "_tree_locked", side_effect=swapped):
            with self.assertRaises(repomap.RepoError) as refused:
                repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertIn("现在不是 covey", str(refused.exception))

    def test_an_old_layouts_worktree_is_locked_where_the_topics_sandbox_may_write(self):
        """A worktree's lock is in its repository's git directory, which a Codex turn writing the repository may write
        (core/topic_repos.py writable_roots) whatever the layout: an old ``<仓库>-<时间>-<id8>`` one, in the worktree root the
        sandbox may not write in, is taken up in the turn, not put off to a next turn that could not write it either; the
        cleaning takes the same lock."""
        import errno

        from covey.core import file_lock as locks
        state, rel, topic = self.ctx.state_dir, "covey-20261120-101010-aaaa1111", "aaaa1111-12"
        tree = self.known_worktree(rel, topic, 12)
        roots = [Path(root) for root in topic_repos.writable_roots(
            read_json(state / "topics" / topic / "topic.json"),
            worktrees=topic_repos.topic_worktrees(12, topic, worktrees.worktree_root()))]
        self.assertFalse(any(tree.parent.is_relative_to(root) for root in roots))
        opened = locks.open_lock

        def sandboxed(path, *args, **kwargs):
            if not any(Path(path).is_relative_to(root) for root in roots):
                raise PermissionError(errno.EACCES, "outside the sandbox")
            return opened(path, *args, **kwargs)

        with mock.patch.object(locks, "open_lock", side_effect=sandboxed):
            made = repomap.use({"state": state, "topic": topic}, "covey", write=True)
        self.assertEqual((made["worktree"], made["note"]), (str(tree), ""))
        with file_lock(repomap.worktree_lock(tree, topic_repos.repo_of(str(repomap.read(state)[0].path)))):
            words = self.op(what="worktrees_prune", paths=[rel])[1]
        self.assertEqual(words.splitlines()[-1].split("：", 1)[1], "跳过，有话题正在用它")
        self.assertTrue((tree / ".git").is_file())

    def test_worktrees_prune_reads_the_processes_for_each_and_keeps_one_it_cannot_tell(self):
        """The processes are read for each worktree as it comes, not once a batch: one opened in the second while the first is
        removed keeps the second. A process table that cannot be read keeps it, saying so; processes whose open files cannot be
        read are said beside 已删除."""
        root = self.worktrees_root()
        first, second, third = (self.make_worktree(root, f"T{n}-{id8}/covey", "covey")
                                for n, id8 in ((12, "aaaa1111"), (13, "bbbb2222"), (14, "cccc3333")))
        for topic, number in (("aaaa1111-12", 12), ("bbbb2222-13", 13), ("cccc3333-14", 14)):
            self.make_topic(topic, number, "done", ago=2 * 86400)
        git, opened = worktrees.remove_worktree, []

        def removing(target):
            opened.append(subprocess.Popen(["sleep", "60"], cwd=second))  # Someone opens a shell in the next one.
            return git(target)

        try:
            with mock.patch.object(worktrees, "remove_worktree", side_effect=removing):
                _, words = self.op(what="worktrees_prune", paths=["T12-aaaa1111/covey", "T13-bbbb2222/covey"])
        finally:
            for each in opened:
                each.kill()
                each.wait()
        self.assertEqual([line.split("：", 1)[1][:3] for line in words.splitlines()[1:]], ["已删除", "跳过，"])
        self.assertIn("有进程正在这个目录里", words)
        self.assertTrue(second.is_dir() and not first.exists())
        with mock.patch.object(worktrees, "paths_in_use_report", side_effect=PermissionError()):
            state_word, words = self.op(what="worktrees_prune", paths=["T14-cccc3333/covey"])
        self.assertEqual((state_word, words.splitlines()[-1].split("：", 1)[1]),
                         ("failed", "跳过，读不了进程表（PermissionError），确认不了没有进程在用"))
        with mock.patch.object(worktrees, "paths_in_use_report", return_value=(set(), 2)):
            _, words = self.op(what="worktrees_prune", paths=["T14-cccc3333/covey"])
        self.assertEqual(words.splitlines()[-1].split("：", 1)[1], "已删除（有 2 个进程的打开文件读不了，只看了它们的当前目录）")
        self.assertFalse(third.exists())

    def test_a_scan_that_fails_or_cannot_start_never_shows_a_partial_list_and_lets_the_next_try(self):
        """A scan whose thread cannot start leaves nothing behind, so the next page scans; a root or a topic directory that
        cannot be read keeps the last complete scan (``stale``, ``failed``) rather than showing an empty or partial one."""
        root = self.worktrees_root()
        self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_worktree(root, "T13-bbbb2222/covey", "covey")
        now, real = time.time(), os.scandir
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertEqual(worktrees.worktrees_page(self.ctx.state_dir, now),
                             {"total": 0, "prunable": [], "failed": "扫描没能开始"})
        self.assertNotIn(str(root), worktrees.SCANS)
        self.assertEqual(worktrees.worktrees_page(self.ctx.state_dir, now)["total"], 2)
        for unreadable in (root, root / "T13-bbbb2222"):
            with self.subTest(unreadable=unreadable.name):
                def scandir(path, unreadable=unreadable):
                    if Path(path) == unreadable:
                        raise PermissionError(13, "denied")
                    return real(path)

                with mock.patch("os.scandir", side_effect=scandir):
                    page = worktrees.worktrees_page(self.ctx.state_dir, now)
                self.assertEqual((page["total"], page["stale"], page["failed"]), (2, True, "读不了 worktree 目录（PermissionError）"))
        self.assertEqual(worktrees.worktrees_page(self.ctx.state_dir, now), {"total": 2, "prunable": []})

    def test_a_scan_begun_before_a_prune_does_not_write_over_it_and_one_done_late_is_pushed(self):
        """A scan begun before 清理 and done after it is not kept, by the page (its epoch) nor by app/worktrees.py (a removal
        since it began): the next page is read again, without the one removed. A page shown while a scan was not done moves its
        stamp when that scan ends, so it is built and pushed then."""
        root = self.worktrees_root()
        tree = self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_topic("aaaa1111-12", 12, "done", ago=2 * 86400)
        state = self.ctx.state_dir
        self.assertEqual(len(self.web.worktree_view(state, time.time() - 100)["prunable"]), 1)
        inside, go, ended = threading.Event(), threading.Event(), worktrees.topic_ended

        def reading(*args):
            if threading.current_thread().name == "web-worktrees":
                inside.set()
                self.assertTrue(go.wait(10))
            return ended(*args)

        with mock.patch.object(worktrees, "topic_ended", side_effect=reading):
            self.web.worktree_view(state, time.time(), background=True)  # Old: shown as it was, scanned again behind.
            self.assertTrue(inside.wait(10))
            behind = next(t for t in threading.enumerate() if t.name == "web-worktrees")
            self.assertEqual(self.op(what="worktrees_prune", paths=["T12-aaaa1111/covey"])[0], "done")
            self.assertEqual(self.web.worktree_view(state, time.time())["total"], 0)
            go.set()
            behind.join(10)
        self.assertFalse(tree.exists())
        self.assertEqual(self.web.worktree_view(state, time.time())["total"], 0)  # The late scan was not kept.

        other = self.make_worktree(root, "T13-bbbb2222/covey", "covey")
        self.make_topic("bbbb2222-13", 13, "done", ago=2 * 86400)
        hold, release, real = threading.Event(), threading.Event(), os.scandir

        def scandir(path):
            if Path(path) == root and not hold.is_set():
                hold.set()
                self.assertTrue(release.wait(10))
            return real(path)

        with mock.patch.object(worktrees, "WORKTREE_SECONDS", 0.2), mock.patch("os.scandir", side_effect=scandir):
            scanning = threading.Thread(target=worktrees.worktrees_page, args=(state, time.time()))
            scanning.start()  # Reads the root before the removal below, lists T13 after it.
            self.assertTrue(hold.wait(10))
            self.assertEqual(worktrees.prune_worktrees(state, ["T13-bbbb2222/covey"], time.time())[0].outcome, worktrees.REMOVED)
            release.set()
            scanning.join(10)
        self.assertFalse(other.exists())
        self.assertEqual(worktrees.worktrees_page(state, time.time())["total"], 0)

        hang, now = threading.Event(), time.time() + 1000
        self.addCleanup(hang.set)

        def hanging(path):
            hang.wait(10)
            return real(path)

        with mock.patch.object(worktrees, "WORKTREE_SECONDS", 0.2), mock.patch("os.scandir", side_effect=hanging):
            self.assertTrue(self.web.worktree_view(state, now)["stale"])
            before = self.web.worktree_stamp()
            hang.set()
            for _ in range(300):
                if self.web.worktree_stamp() != before:
                    break
                time.sleep(0.01)
        self.assertNotEqual(self.web.worktree_stamp(), before)  # The scan the page waited for ended: built again now.
        self.assertEqual(self.web.worktree_view(state, now + 1), {"total": 0, "prunable": []})

    def test_a_page_made_while_the_digest_cleans_neither_shows_nor_keeps_the_one_removed(self):
        """The page's prune and the digest's 清掉 count removals per root alike (app/worktrees.py removals): a page being made
        when 清掉 removes a worktree is made again without it, the page's cache does not keep it, and one kept before is no
        longer shown, even to a push, while the stamp moves so 常用路径 is built again."""
        root = self.worktrees_root()
        state = self.ctx.state_dir
        self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_topic("aaaa1111-12", 12, "done", ago=2 * 86400)
        inside, go, ended, pages = threading.Event(), threading.Event(), worktrees.topic_ended, []

        def reading(*args):
            if threading.current_thread().name == "paging" and not inside.is_set():
                inside.set()  # The scan is done and the page is being made.
                self.assertTrue(go.wait(10))
            return ended(*args)

        with mock.patch.object(worktrees, "topic_ended", side_effect=reading):
            paging = threading.Thread(target=lambda: pages.append(self.web.worktree_view(state, time.time())), name="paging")
            paging.start()
            self.assertTrue(inside.wait(10))
            self.assertEqual(worktrees.prune_worktrees(state, ["T12-aaaa1111/covey"], time.time())[0].outcome, worktrees.REMOVED)
            go.set()
            paging.join(10)
        self.assertEqual(pages, [{"total": 0, "prunable": []}])
        self.assertEqual(self.web.worktree_view(state, time.time()), {"total": 0, "prunable": []})

        self.make_worktree(root, "T13-bbbb2222/covey", "covey")
        self.make_topic("bbbb2222-13", 13, "done", ago=2 * 86400)
        now = time.time() + 100
        self.assertEqual(self.web.worktree_view(state, now)["total"], 1)
        before = self.web.worktree_stamp()
        self.assertEqual(worktrees.prune_worktrees(state, ["T13-bbbb2222/covey"], now)[0].outcome, worktrees.REMOVED)
        self.assertNotEqual(self.web.worktree_stamp(), before)
        self.assertEqual(self.web.worktree_view(state, now + 1, background=True), {"total": 0, "prunable": []})

    def test_a_slow_scan_never_writes_back_over_a_refused_prune_or_a_later_scan(self):
        """Scans are numbered as they begin: one begun before a prune was asked for (here refused, the topic runs again, so
        no removal moved) or before the scan kept is not kept, so the worktree it still offers does not come back."""
        root = self.worktrees_root()
        state = self.ctx.state_dir
        tree = self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_topic("aaaa1111-12", 12, "done", ago=2 * 86400)
        now = time.time()
        slow = self.web.scan_begun()
        old = worktrees.worktrees_page(state, now)
        self.assertEqual(len(old["prunable"]), 1)
        upsert_job_record(state, "again", status="running", topic_id="aaaa1111-12", workdir=str(tree))
        with self.assertRaises(ValueError):
            self.web.change_worktrees_prune(self.ctx, {"paths": ["T12-aaaa1111/covey"]})
        self.assertEqual(self.web.worktree_view(state, now)["prunable"], [])
        self.assertFalse(self.web.keep_scan(state, now, old, *slow))
        self.assertEqual(self.web.worktree_view(state, now + 1, background=True)["prunable"], [])

        first, second = self.web.scan_begun(), self.web.scan_begun()
        later = {"total": 1, "prunable": []}
        self.assertTrue(self.web.keep_scan(state, now + 2, later, *second))
        self.assertFalse(self.web.keep_scan(state, now + 2, old, *first))
        self.assertIs(self.web.worktrees[2], later)

    def test_a_page_made_while_worktrees_keep_going_offers_none_of_them_and_reads_again(self):
        """A page made again for each removal (the digest's 清掉 one by one) that never catches up offers nothing, saying
        ``reading``, rather than its last list, which names one removed; the page's cache keeps none, so the next reads again."""
        root = self.worktrees_root()
        state, now = self.ctx.state_dir, time.time()
        rels = [f"T{12 + index}-aaaa111{index}/covey" for index in range(6)]
        for index, rel in enumerate(rels):
            self.make_worktree(root, rel, "covey")
            self.make_topic(f"aaaa111{index}-{12 + index}", 12 + index, "done", ago=2 * 86400)
        self.assertEqual(worktrees.worktrees_page(state, now)["total"], 6)
        offered, kept = worktrees.prunable_of, self.web.keep_scan

        def removing(*args):  # One more removed as each page is made.
            page = offered(*args)
            self.assertEqual(worktrees.prune_worktrees(state, [rels.pop()], now)[0].outcome, worktrees.REMOVED)
            return page

        with mock.patch.object(worktrees, "prunable_of", side_effect=removing):
            self.assertEqual(worktrees.worktrees_page(state, now), {"total": 3, "prunable": [], "reading": True})

        def saving(*args):  # One more removed as each page is kept.
            self.assertEqual(worktrees.prune_worktrees(state, [rels.pop()], now)[0].outcome, worktrees.REMOVED)
            return kept(*args)

        with mock.patch.object(self.web, "keep_scan", side_effect=saving):
            page = self.web.worktree_view(state, now)
        self.assertEqual((page["prunable"], page["reading"], self.web.worktrees), ([], True, None))
        self.assertEqual(self.web.worktree_view(state, now)["total"], 1)

    def test_a_first_scan_that_failed_is_read_again_once_it_is_old_with_nothing_else_moving(self):
        """A scan that failed before any complete one (a topic directory that cannot be read at start) moves 常用路径's stamp
        once WORKTREE_SECONDS old, so a build reads it again without waiting for the next full build; and a worktree whose
        ``.git`` cannot be read fails the scan, keeping the last complete one and its branch, never shown on none."""
        root = self.worktrees_root()
        state, real = self.ctx.state_dir, os.scandir
        tree = self.make_worktree(root, "T12-aaaa1111/covey", "covey")
        self.make_topic("aaaa1111-12", 12, "done", ago=2 * 86400)

        def scandir(path):
            if Path(path) == root / "T12-aaaa1111":
                raise PermissionError(13, "denied")
            return real(path)

        now = time.time()
        with mock.patch("os.scandir", side_effect=scandir):
            self.assertEqual(self.web.worktree_view(state, now), {"total": 0, "prunable": [],
                                                                   "failed": "读不了 worktree 目录（PermissionError）"})
        before = self.web.worktree_stamp()
        self.assertEqual(self.web.worktree_stamp(), before)  # Not yet old.
        with mock.patch.object(web_settings, "WORKTREE_SECONDS", 0):
            self.assertNotEqual(self.web.worktree_stamp(), before)
        page = self.web.worktree_view(state, now + web_settings.WORKTREE_SECONDS + 1)
        self.assertEqual((page["total"], page["prunable"][0]["branch"]), (1, "topic/T12-aaaa1111-covey"))

        reads = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == tree / ".git":
                raise PermissionError(13, "denied")
            return reads(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_text):
            page = worktrees.worktrees_page(state, time.time())
        self.assertEqual((page["stale"], page["failed"], page["prunable"][0]["branch"]),
                         (True, "读不了 worktree 目录（PermissionError）", "topic/T12-aaaa1111-covey"))

    def test_worktrees_prune_with_nothing_removed_is_a_refusal_and_a_bad_list_is_refused(self):
        root = self.worktrees_root()
        dirty = self.make_worktree(root, "T13-bbbb2222/covey", "covey")
        (dirty / "w.txt").write_text("x")
        state, words = self.op(what="worktrees_prune", paths=[str(dirty)])
        self.assertEqual(state, "failed")
        self.assertIn("删掉 0 个", words)
        self.assertTrue(dirty.exists())
        for paths in ("x", [], [1], [""], ["a" * 501], ["a"] * 0 + [f"p{n}" for n in range(51)]):
            self.assertEqual(self.op(what="worktrees_prune", paths=paths)[0], "failed", paths)
        self.assertEqual(self.op(operator="ou_other", what="worktrees_prune", paths=[str(dirty)]), ("failed", web_settings.OWNER_ONLY))
        self.assertTrue(dirty.exists())

    def test_the_old_workspace_changes_still_come_in_and_follow_into_the_map(self):
        self.worktrees_root()
        extra = self.make_repo(self.root / "g" / "extra")
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "已添加工作区 extra，也加进了常用路径"))
        self.assertIn("extra", [r.name for r in repomap.read(self.ctx.state_dir)])
        self.assertIn("extra", [w["name"] for w in self.snap()["workspace"]["items"]])  # The old page has it too.
        self.assertEqual(self.op(what="workspace_add", path=str(extra)), ("done", "该目录已在列表中：extra"))
        self.assertEqual([r.name for r in repomap.read(self.ctx.state_dir)].count("extra"), 1)
        self.assertEqual(self.op(what="workspace_remove", workspace="extra"), ("done", "已从列表移除 extra，磁盘目录未删除"))
        self.assertNotIn("extra", [r.name for r in repomap.read(self.ctx.state_dir)])
        self.assertTrue(extra.is_dir())
        self.assertEqual(self.op(what="workspace_prune"), ("done", "已从列表移除 1 项，磁盘目录未删除"))  # 'gone'
        self.assertNotIn("gone", [r.name for r in repomap.read(self.ctx.state_dir)])
        self.assertIn("docs", [r.name for r in repomap.read(self.ctx.state_dir)])

    def test_nodes_added_by_ssh_off_the_inbox_and_removed(self):
        from covey.app.web import web_panels
        from covey.core import nodes
        ran = []
        gateway = mock.Mock(tls=mock.Mock(spki="pin"), address="hub:7443")
        self.enterContext(mock.patch.object(web_panels, "ssh_join", side_effect=lambda log, alias, args, command: (
            ran.append((alias, args, command)) or f"✓ {alias} 已装好")))
        ctx = self.web.context()
        started = []
        with mock.patch.object(nodes, "open_join", return_value="tok") as opened:
            words = web_panels.node_add(ctx, gateway, {"name": "box1", "ssh": "me@box1 -p 22"}, self.logs.append,
                                        start=started.append)
        self.assertIn("正在经 SSH 登录 box1", words)
        opened.assert_called_once_with(ctx.state_dir, "box1", "box1", via="ssh")
        self.assertEqual(web_panels.read_joins(ctx.state_dir)["box1"]["state"], "joining")
        self.assertEqual(ran, [])  # Not in the inbox's thread.
        started[0]()
        self.assertEqual(ran[0][1], ["me@box1", "-p", "22"])
        self.assertEqual(web_panels.read_joins(ctx.state_dir)["box1"]["state"], "done")
        self.assertEqual(web_panels.read_joins(ctx.state_dir)["box1"]["message"], "box1 已装好")
        with self.assertRaisesRegex(ValueError, "通过 SSH"):
            web_panels.node_add(ctx, gateway, {"name": "box2", "ssh": ""}, self.logs.append)
        with self.assertRaisesRegex(ValueError, "本机执行命令"):
            web_panels.node_add(ctx, gateway, {"name": "box2", "ssh": "-oProxyCommand=sh me@x"}, self.logs.append)
        with self.assertRaisesRegex(ValueError, "本机不能移除"):
            web_panels.node_remove(ctx, gateway, {"alias": nodes.LOCAL})
        with mock.patch.object(nodes, "revoke", return_value=True):
            self.assertIn("已移除 box1", web_panels.node_remove(ctx, gateway, {"alias": "box1"}))
        gateway.revoke_now.assert_called_once_with("box1")
        self.assertEqual(web_panels.node_row({"alias": "box1", "title": "box1", "line": "🟠 box1 · CPU 3% · 内存 90%", "local": False}),
                         {"alias": "box1", "title": "box1", "dot": "tight", "line": "CPU 3% · 内存 90%", "grey": "", "local": False})

    def test_the_proxy_changes_are_the_cards(self):
        from covey.app.web import web_panels
        from covey.cards import proxy_panel as proxy_cards
        commands = mock.Mock(cmd_disable=lambda *a: "代答已关闭", set_paused=lambda ctx, key, paused: f"{key} paused={paused}")
        proxy = mock.Mock(commands=commands, settings=lambda ctx: {"enabled": True})
        panel = mock.Mock(proxy=proxy, pick=lambda ctx, kind, option: "⚠️ 这个模型已不在可选目录中，请重新选择。")
        ctx = self.web.context()
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "disable"}), "代答已关闭")
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "enable"}), "代答已经是开启的")
        with self.assertRaisesRegex(ValueError, "不在可选目录"):
            web_panels.proxy_change(ctx, panel, {"op": "row", "kind": proxy_cards.TIER_MODEL, "option": "x"})
        with self.assertRaisesRegex(ValueError, "白名单里已经没有"):
            web_panels.proxy_change(ctx, panel, {"op": "pause", "contact": "nobody"})

    def test_the_proxy_whitelist_takes_an_email_and_the_login_says_its_state(self):
        """T1001: 添加 by e-mail on the page, the one person the owner's contact search finds with exactly it; its login is ok,
        out or unknown (not checked yet), not only true or false."""
        from covey.app.web import web_panels
        person = {"kind": "p2p", "target": "ou_1", "key": "p2p:ou_1", "name": "演示同事", "email": "su@example.com"}
        found = {"state": "unique", "candidates": [person]}
        commands = mock.Mock(lookup=mock.Mock(side_effect=lambda profile, entries: [found]),
                             add_contact=lambda ctx, settings, c: f"已加入白名单：{c['name']}（私聊）。")
        proxy = mock.Mock(commands=commands, settings=lambda ctx: {"enabled": True, "user_profile": "me"})
        panel = mock.Mock(proxy=proxy)
        ctx = self.web.context()
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "add", "email": " Su@Example.com "}), "已加入白名单：演示同事（私聊）。")
        commands.lookup.assert_called_once_with("me", [("Su@Example.com", ["Su@Example.com"])])
        with self.assertRaisesRegex(ValueError, "邮箱格式不对"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "email": "su at example"})
        found.update(state="none", candidates=[])
        with self.assertRaisesRegex(ValueError, "没找到这个邮箱"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "email": "nobody@example.com"})
        found.update(state="choices", candidates=[{**person, "email": "su2@example.com"}])  # Similar, not this e-mail.
        with self.assertRaisesRegex(ValueError, "没找到这个邮箱"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "email": "su@example.com"})
        proxy.settings = lambda ctx: {"enabled": True}
        with self.assertRaisesRegex(ValueError, "COVEY_PROXY_PROFILE"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "email": "su@example.com"})
        for seen, enabled, login in (((True, 1.0), True, "ok"), ((False, 1.0), True, "out"), (None, True, "unknown"),
                                     ((False, 1.0), False, "unknown")):
            proxy = mock.Mock(settings=lambda ctx, on=enabled: {"enabled": on, "user_profile": "me"}, web_login=mock.Mock(login_seen=seen),
                              web=mock.Mock(problems=lambda ctx, settings: []))
            with mock.patch("covey.app.launch_models.available_models", return_value={}), \
                    mock.patch("covey.cards.proxy_panel.model_rows", return_value=[]):
                data = web_panels.proxy_tab(ctx, mock.Mock(proxy=proxy, current=lambda settings, choices: None), web_settings.row,
                                            web_settings.LIMIT)
            self.assertEqual(data["login"], login, (seen, enabled))

    def test_the_proxy_whitelist_supports_query_and_group_members_batch_add(self):
        from covey.app.web import web_panels
        group = {"kind": "group", "target": "oc_team", "key": "group:oc_team", "name": "产品 研发群"}
        p1 = {"kind": "p2p", "target": "ou_a", "key": "p2p:ou_a", "name": "张三", "email": "a@example.com"}
        p2 = {"kind": "p2p", "target": "ou_b", "key": "p2p:ou_b", "name": "张三丰", "email": "b@example.com"}
        commands = mock.Mock(
            lookup=mock.Mock(side_effect=[
                [{"state": "choices", "candidates": [p1, p2]}],
                [{"state": "choices", "candidates": [p1]}],
                [{"state": "unique", "candidates": [group]}],
                [{"state": "unique", "candidates": [group]}],
            ]),
            add_contact=lambda ctx, settings, c: f"已加入白名单：{c['name']}。",
            group_members=mock.Mock(return_value=([{"open_id": "ou_owner", "name": "我自己"}, {"open_id": "ou_a", "name": "张三"}, {"open_id": "ou_b", "name": "李四"}], 3, 0, True)),
            add_contacts=mock.Mock(return_value=([{"key": "p2p:ou_a"}, {"key": "p2p:ou_b"}], [])),
        )
        proxy = mock.Mock(commands=commands, settings=lambda ctx: {"enabled": True, "user_profile": "me", "owner_user_id": "ou_owner"})
        panel = mock.Mock(proxy=proxy)
        ctx = self.web.context()
        with self.assertRaisesRegex(ValueError, "一次只能添加一个"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "query": "张三, 李四"})
        with self.assertRaisesRegex(ValueError, "匹配到多个结果"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "query": "张三"})
        with self.assertRaisesRegex(ValueError, "近似结果"):
            web_panels.proxy_change(ctx, panel, {"op": "add", "query": "张"})
        self.assertEqual(web_panels.proxy_change(ctx, panel, {"op": "add", "query": "产品 研发群"}), "已加入白名单：产品 研发群。")
        self.assertEqual(commands.lookup.call_args.args[1], [("产品 研发群", ["产品 研发群"])])
        receipt = web_panels.proxy_change(ctx, panel, {"op": "add", "query": "产品 研发群", "group_members": True})
        self.assertIn("加入 2 位成员", receipt)
        founds_passed = commands.add_contacts.call_args.args[2]
        self.assertEqual([x["target"] for x in founds_passed], ["ou_a", "ou_b"])

    def test_the_pages_qr_login_state_and_a_sender_that_cannot_show_its_qr_on_the_page(self):
        """T1001: the page's QR login as <proxy>/web-login.json says it (a QR past its time is expired, no image), an hour at most;
        a sender whose login cannot hand its QR to the page is refused with where to log in instead."""
        from covey.app.web import web_panels
        from covey.app.proxy.proxy_commands import WEB_LOGIN, ProxyCommands
        from covey.core import proxy as records
        from covey.core.state import write_json
        state = self.ctx.state_dir
        path = records.proxy_dir(state) / WEB_LOGIN
        self.assertEqual(web_panels.web_login_state(state), {})
        write_json(path, {"state": "waiting", "at": 1000, "until": 1180, "image": "data:image/png;base64,AAAA"})
        self.assertEqual(web_panels.web_login_state(state, now=1100)["qr"],
                         {"state": "waiting", "at": 1000, "until": 1180, "image": "data:image/png;base64,AAAA"})
        expired = web_panels.web_login_state(state, now=1200)["qr"]
        self.assertEqual((expired["state"], "image" in expired), ("failed", False))
        self.assertIn("过期", expired["words"])
        self.assertEqual(web_panels.web_login_state(state, now=1000 + 3601), {})
        write_json(path, {"state": "waiting", "at": 1000, "until": 1180, "image": "javascript:alert(1)"})
        self.assertNotIn("image", web_panels.web_login_state(state, now=1100)["qr"])
        proxy = mock.Mock(settings=lambda ctx: {"enabled": True, "user_profile": "me"}, web_login=mock.Mock(spec=["login"]))
        hook = mock.Mock(send_problem=lambda settings: "")
        with mock.patch("covey.core.extensions.hook", return_value=hook):
            with self.assertRaisesRegex(ValueError, "飞书代答卡"):
                web_panels.proxy_change(self.web.context(), mock.Mock(proxy=mock.Mock(commands=ProxyCommands(proxy))), {"op": "login"})

    def test_the_usage_item_is_the_cards_count(self):
        from covey.app.panels import weekly_usage
        with mock.patch.object(weekly_usage, "summarize", wraps=weekly_usage.summarize) as summarize:
            found = self.web.usage(now=1_800_000_000)
        summarize.assert_called_once()
        self.assertEqual((found["days"], found["tasks"]), (weekly_usage.WINDOW_DAYS, 0))
        # v24: the same count by local day and by the page's ranges, for its 用量 page.
        self.assertEqual(len(found["history"]["days"]), weekly_usage.HISTORY_DAYS)
        self.assertEqual([span["days"] for span in found["history"]["spans"]], list(weekly_usage.SPANS))
        json.dumps(found)  # Pushed as JSON: no Counter left.
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        self.assertEqual([i["key"] for i in sync.settings_items("oc_dm", 0.0, True)], ["settings", "usage"])
        self.assertEqual([i["key"] for i in sync.settings_items("oc_dm", 1.0, False)], [])

    def test_the_usage_detail_goes_on_its_own_on_a_full_look_at_most_every_five_minutes(self):
        """用量明细 (v51): the days by topic and model, its own request from its own thread (the biggest item, not with the 设置 each
        minute, its first read after a restart holding up no other push), on a full look once DETAIL_SECONDS passed, only when it
        changed; a page that refuses the key is logged and tried later."""
        import threading
        from covey.app.web import web_sync as app_sync
        found = self.web.usage_detail(now=1_800_000_000)
        self.assertEqual(sorted(found), ["at", "days", "first", "models", "projects", "topics"])
        self.assertEqual(len(found["days"]), 90)
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        sent = []
        sync.client.request = lambda method, path, body: sent.append(body)

        def push(at, full=True):
            started = sync.push_usage_detail(at, full=full)
            for thread in threading.enumerate():
                if thread.name == "web-usage-detail":
                    thread.join(10)
            return started
        self.assertFalse(push(1000.0, full=False))  # Only on a full look.
        self.assertTrue(push(1000.0))
        self.assertEqual([(each["type"], each["key"]) for body in sent for each in body["items"]], [("settings", "usage_detail")])
        self.assertFalse(push(1000.0 + app_sync.DETAIL_SECONDS - 1))  # Too soon.
        self.assertTrue(push(1000.0 + app_sync.DETAIL_SECONDS))
        self.assertEqual(len(sent), 1)  # Unchanged: the rev is the same, nothing is sent again.
        with sync.detail_lock:  # One under way: no second thread.
            self.assertFalse(sync.push_usage_detail(1000.0 + 9 * app_sync.DETAIL_SECONDS, full=True))
        sync.sent.clear()

        def refuse(method, path, body):
            raise OSError("refused")
        sync.client.request = refuse
        self.assertEqual(sync.post_usage_detail(1000.0 + 3 * app_sync.DETAIL_SECONDS), 0)
        self.assertTrue(any("web usage detail not pushed (1)" in line for line in self.logs))
        sync.client.request = lambda method, path, body: sent.append(body)
        sync.client.body_bytes = lambda: 100  # A page that takes less than the item: not sent, said why.
        sync.detail_failed, self.logs[:] = 0, []
        self.assertEqual(sync.post_usage_detail(1000.0 + 4 * app_sync.DETAIL_SECONDS), 0)
        self.assertEqual(len(sent), 1)
        self.assertTrue(any("web usage detail not pushed (1)" in line and "more than the page takes" in line for line in self.logs))

    def test_dismiss_on_the_page_takes_the_topic_off_the_board_as_the_card_does(self):
        from support.records import write_topic
        from covey.app.panels import pins
        topic = "e" * 32
        write_topic(self.ctx.state_dir, topic_id=topic, chat_id="oc_dm", harness_id="claude", topic_number=9)

        def run(**row):
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
                return self.ops.run({"kind": "dismiss", "op_id": "op9", "payload": {}, **row})

        # The Feishu pins off (COVEY_PINNED_OVERVIEW=0) as on: 不管了 is kept in the board's record all the same, and every reader
        # leaves the topic out (app/panels/pins.py look); before, the page had no way to clear a stop.
        with mock.patch.dict(os.environ, {pins.OVERVIEW_ENV: "0"}):
            self.assertEqual(run(topic_key=topic), ("done", "已从看板拿掉"))
            self.assertEqual(run(topic_key=topic), ("done", "已经拿掉了"))
            self.assertEqual(run(topic_key="f" * 32)[0], "failed")
        record = json.loads(pins.record_path(self.ctx.state_dir, "oc_dm").read_text())
        self.assertIn(topic, record["dismissed"])

    def test_the_retired_reply_doc_row_is_gone_refused_from_an_older_page_and_kept_in_the_file(self):
        """长回答 is retired (docs/legacy.md): 新话题 no longer ends with its row, a page drawn before that changes it is told
        REPLY_DOC_RETIRED and nothing changes, and a file's ``reply_doc`` loads, is not read and is written back as it was
        (``KEPT``) so an older release goes on reading it."""
        write_json(settings.path(self.ctx.state_dir), {"schema_version": 1, "reply_doc": "doc"})
        rows = {r["kind"] for r in self.snap()["config"]["topic"]["rows"]}
        self.assertNotIn(cards.REPLY_DOC, rows)
        self.assertFalse(hasattr(settings.load(self.ctx.state_dir), "reply_doc"))
        before = settings.path(self.ctx.state_dir).read_bytes()
        for option in ("doc", "card"):
            self.assertEqual(self.op(what="row", kind=cards.REPLY_DOC, option=option), ("failed", cards.REPLY_DOC_RETIRED))
        self.assertEqual(settings.path(self.ctx.state_dir).read_bytes(), before)
        self.assertEqual(self.op(what="row", kind=cards.SUBAGENTS, option="same")[0], "done")
        saved = read_json(settings.path(self.ctx.state_dir))
        self.assertEqual((saved["reply_doc"], saved["subagents"]), ("doc", "same"))

    def test_each_row_says_when_its_change_takes_effect(self):
        """T970: every row of 配置 says ``when`` its change takes effect (the page's grey line under its section), the same thing its
        saved notice says: a new topic's, the butler's (and the leads' with projects on; a Harness after the turn in hand), the
        background calls', 子 Agent every Claude Code turn's (the leads' too with projects on)."""
        def whens():
            config = self.snap()["config"]
            return {r["kind"]: r["when"] for r in [*config["topic"]["rows"], *config["main"]["rows"], *config["assist"]["rows"],
                                                   *config["more"]]}
        found = whens()
        self.assertEqual(found[cards.TOPIC_HARNESS], web_rules.WHEN_TOPIC)
        self.assertEqual(found[cards.HARNESS], web_rules.WHEN_BUTLER_HARNESS)
        self.assertEqual(found[cards.ASSIST], web_rules.WHEN_ASSIST)
        self.assertEqual(found[cards.SUBAGENTS], web_rules.WHEN_SUBAGENTS)
        others = {found[kind] for kind in (cards.PROVIDER, cards.MODEL, cards.EFFORT, cards.COMPACT) if kind in found}
        self.assertEqual(others, {web_rules.WHEN_BUTLER})
        self.assertTrue(all(found.values()))
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            found = whens()
        self.assertEqual(found[cards.HARNESS], web_rules.WHEN_ROLES_HARNESS)
        self.assertTrue({found[kind] for kind in (cards.PROVIDER, cards.MODEL, cards.EFFORT, cards.COMPACT) if kind in found}
                        <= {web_rules.WHEN_ROLES})
        self.assertEqual(found[cards.SUBAGENTS], "用 Claude Code 的话题、管家和负责人下一轮起生效")
        # The card's receipt of 子 Agent says the same (it is no new topic's default), the leads too with projects on.
        self.assertEqual(self.op(what="row", kind=cards.SUBAGENTS, option="same"),
                         ("done", "已保存：用 Claude Code 的话题和管家下一轮起照这个来。"))
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            self.assertEqual(self.op(what="row", kind=cards.SUBAGENTS, option="light"),
                             ("done", "已保存：用 Claude Code 的话题、管家和负责人下一轮起照这个来。"))

    def test_the_proxy_pages_model_rows_are_the_pages_to_change(self):
        """2026-11-19 live: the rows came out read only (the 设置 rows' EDITABLE knows no 代答 kind)."""
        from covey.app.web import web_panels
        from covey.cards import proxy_panel as proxy_cards
        from covey.cards.launch_config import Setting
        proxy = mock.Mock(settings=lambda ctx: {"enabled": True, "user_profile": "me"}, web_login=mock.Mock(login_seen=(True, 1.0)),
                          web=mock.Mock(problems=lambda ctx, settings: []))
        panel = mock.Mock(proxy=proxy, current=lambda settings, choices: None)
        rows = [Setting("p_model", "模型", proxy_cards.TIER_MODEL, "m1", [("m1", "M1"), ("m2", "M2")])]
        with mock.patch("covey.app.launch_models.available_models", return_value={}), \
                mock.patch("covey.cards.proxy_panel.model_rows", return_value=rows):
            data = web_panels.proxy_tab(self.web.context(), panel, web_settings.row, web_settings.LIMIT)
        self.assertEqual([(r["kind"], r["editable"]) for r in data["rows"]], [(proxy_cards.TIER_MODEL, True)])
        self.assertEqual(data["rows"][0]["when"], web_panels.PROXY_WHEN)  # T970: the grey line under the rows.
        self.assertTrue(data["login_ok"])

    # -- 网页开新话题 (data contract v16, T554 round three) -----------------------------------------------------------

    def test_the_launch_catalog_is_the_launch_cards_reading(self):
        data = self.snap()["launch"]
        if FIXTURE:
            with open(FIXTURE.replace(".json", "-launch.json"), "w") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
        keys = [m["key"] for m in data["models"]]
        self.assertIn(data["preselect"]["model"], keys)
        for model in data["models"]:
            self.assertIn(model["start_budget"], [b["value"] for b in model["budgets"]], model["key"])
            # The budgets by name, as the 设置 card lists them (T615): no 推荐, no 模型原生默认; the default one is a level too.
            self.assertNotIn(RECOMMENDED, [b["value"] for b in model["budgets"]], model["key"])
            self.assertNotIn("推荐", " ".join(b["text"] for b in model["budgets"]), model["key"])
            self.assertIn(model["default_budget"], [b["value"] for b in model["budgets"]], model["key"])
            self.assertTrue(model["harness_title"])
        chosen = next(m for m in data["models"] if m["key"] == data["preselect"]["model"])
        self.assertIn(data["preselect"]["effort"], [b["value"] for b in chosen["budgets"]])
        # v43: a new topic starts in the home; the catalog has no workspace to preselect and no run modes (app/web/web_launch.py).
        self.assertNotIn("workspace", data["preselect"])
        self.assertNotIn("run_modes", data)

    def test_the_launch_catalog_names_a_gateways_provider_as_the_model_selects_do(self):
        """``provider_name``: the provider as a model's name says it (Codex · Acme · …), '' for the Harness's own, so the page's
        new-topic tags and the settings' model button name a gateway's model the way the selects do."""
        from covey.app import launch_models
        real = launch_models.available_models

        def with_gateway(topics, ctx):
            found = real(topics, ctx)
            own = found["codex:codex-model"]
            found["codex:acme/codex-model"] = {**own, "model": "acme/codex-model", "provider": "acme", "provider_title": "Acme",
                                               "source": "Acme", "label": "Codex · Acme · Codex Model"}
            return found
        with mock.patch.object(launch_models, "available_models", with_gateway):
            models = {m["key"]: m for m in self.snap()["launch"]["models"]}
        self.assertEqual((models["codex:acme/codex-model"]["provider_title"], models["codex:acme/codex-model"]["provider_name"]),
                         ("Acme", "Acme"))
        self.assertEqual(models["codex:codex-model"]["provider_name"], "")

    def launch(self, op_id="op-l1", **payload):
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "launch", "op_id": op_id, "payload": payload})

    def test_a_launch_from_the_page_opens_a_topic_that_starts_at_once_and_is_remembered(self):
        from covey.app.launch.launch import launch_defaults
        from covey.core.jobs import find_job_record
        catalog = self.snap()["launch"]
        model = catalog["models"][-1]
        sent = []
        self.app.messenger.create_and_send_card = mock.Mock(side_effect=lambda *a, **k: (sent.append(a[2]), ("card1", "om_root1"))[1])
        state, words = self.launch(text="把账单整理一下\n第二行", model=model["key"], effort=model["start_budget"], workspace="docs",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertRegex(words, r"已开 .*「把账单整理一下」：直接开工")
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-l1.json").read_text())
        topic = json.loads((self.ctx.state_dir / "topics" / record["topic_id"] / "topic.json").read_text())
        self.assertEqual((topic["harness_id"], topic["workspace_name"], topic["origin"]["kind"]),
                         (model["harness"], "docs", "web"))
        job = find_job_record(self.ctx.state_dir, "web-op-l1")
        self.assertEqual(job["topic_id"], record["topic_id"])
        self.assertEqual(launch_defaults(self.ctx.state_dir, "oc_dm")["model_choice"], model["key"])
        self.assertEqual(self.snap()["launch"]["preselect"]["model"], model["key"])  # The next one preselects it.
        # The same operation again: the same topic, nothing sent again.
        self.assertEqual(self.launch(text="把账单整理一下", model=model["key"], effort=model["start_budget"], workspace="docs"),
                         ("done", words))
        self.assertEqual(len(sent), 1)

    def test_a_launch_is_done_before_its_choice_is_remembered_and_its_task_card_comes_from_its_runner(self):
        """T1083 (2026-12-01): the topic card (its id is the topic's) before the ack; what the next launch preselects after it, and
        the first turn's task card from its task runner as the turn starts (app/submission.py web_hold)."""
        from covey.app import card_lanes, submission
        from covey.app.launch.launch import launch_defaults
        from covey.core.jobs import find_job_record
        model = self.snap()["launch"]["models"][-1]
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card3", "om_root3"))
        with card_lanes.collecting() as later:
            state, words = self.launch("op-l7", text="把账单整理一下", model=model["key"], effort=model["start_budget"],
                                       redaction="off")
        self.assertEqual(state, "done", words)
        self.assertFalse((self.ctx.state_dir / "launch-defaults.json").exists())  # Not remembered yet.
        self.assertEqual(find_job_record(self.ctx.state_dir, "web-op-l7")["status"], "queued")
        queued = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((queued.card_deferred, queued.card_after, queued.progress), (True, submission.WEB_HOLD, None))
        card_lanes.run_follow_ups(later, self.app.runtime.log)
        self.assertEqual(launch_defaults(self.ctx.state_dir, "oc_dm")["model_choice"], model["key"])
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-l7.json").read_text())
        self.assertTrue(record["remembered"])

    def test_a_home_launch_from_the_page_writes_the_topics_start_and_slug_once(self):
        """Seam W2 ↔ W1 (T870): the page's home start goes through app/butler/butler_topics.py bind_topic, which marks it as every home
        start is marked (core/topics.py mark_home): ``home_start``, ``started_at`` the launch's time, ``slug`` of its title."""
        model = self.snap()["launch"]["models"][-1]
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card2", "om_root2"))
        state, words = self.launch("op-h1", text="fix the README links", model=model["key"], effort=model["start_budget"],
                                   redaction="off")
        self.assertEqual(state, "done", words)
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-h1.json").read_text())
        topic = json.loads((self.ctx.state_dir / "topics" / record["topic_id"] / "topic.json").read_text())
        self.assertEqual((topic["home_start"], topic["started_at"], topic["slug"]), (True, record["at"], "fix-the-readme-links"))

    def test_a_launch_with_files_gives_the_first_turn_its_attachments_and_one_that_cannot_be_taken_opens_nothing(self):
        """T616 21:46 (data contract v25): the new-topic page's + and pasted screenshots go with the first turn, as a say's files do."""
        import base64
        from covey.core.jobs import find_job_record
        from covey.app.web.web_push_client import WebError
        model = self.snap()["launch"]["models"][0]
        uploads = {"a" * 32: ("图.png", "image/png", b"png-bytes"), "b" * 32: ("计划.md", "text/markdown", "- 一\n".encode())}

        def fetch(method, path):
            query = dict(part.split("=", 1) for part in path.split("?", 1)[1].split("&"))
            if query["id"] not in uploads:
                raise WebError("http 404", 404)
            name, mime, data = uploads[query["id"]]
            if path.startswith("/sync/upload/part"):
                return {"n": 0, "data": base64.b64encode(data).decode()}
            return {"id": query["id"], "name": name, "mime": mime, "size": len(data), "parts": 1, "done": True}
        self.ops.fetch = fetch
        sent = []
        self.app.messenger.create_and_send_card = mock.Mock(side_effect=lambda *a, **k: (sent.append(a[2]), ("card1", "om_rootf"))[1])
        base = dict(text="看看这两个", model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct", redaction="off")
        state, words = self.launch("op-lf0", **base, files=[{"id": "c" * 32, "name": "过期.pdf", "mime": "application/pdf"}])
        self.assertEqual((state, words), ("failed", "附件 过期.pdf 取不到：已过期或没传完"))
        self.assertEqual(sent, [])  # Nothing opened.
        state, words = self.launch("op-lf1", **base, files=[{"id": "a" * 32, "name": "图.png", "mime": "image/png"},
                                                            {"id": "b" * 32, "name": "计划.md", "mime": "text/markdown"}])
        self.assertEqual(state, "done", words)
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-lf1.json").read_text())
        media = self.ctx.state_dir / "topics" / record["topic_id"] / "incoming_media"
        saved = sorted(media.iterdir())
        self.assertEqual([p.read_bytes() for p in saved], [b"png-bytes", "- 一\n".encode()])
        job = find_job_record(self.ctx.state_dir, "web-op-lf1")
        history = (self.ctx.state_dir / "topics" / record["topic_id"] / "history.jsonl").read_text()
        self.assertIn("收到的附件（已下载到本地）", history)
        self.assertIn(str(saved[0]), history)
        self.assertEqual(job["topic_id"], record["topic_id"])
        self.assertFalse((self.ctx.state_dir / "web" / "launches" / "op-lf1.files").exists())  # Moved, and the empty folder gone.

    def test_a_launch_is_checked_as_the_cards_start_checks_it(self):
        model = self.snap()["launch"]["models"][0]
        base = dict(text="x", model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct")
        self.assertEqual(self.launch("op-b1", **{**base, "model": "nope:none"}), ("failed", "这个模型已不在可选目录中，请重新选"))
        self.assertEqual(self.launch("op-b2", **{**base, "effort": "nope"}), ("failed", "这个模型没有这一档思考预算，请重新选"))
        self.assertEqual(self.launch("op-b3", **{**base, "workspace": "elsewhere"}), ("failed", "没有登记工作区「elsewhere」，请重新选"))
        self.assertEqual(self.launch("op-b4", **{**base, "text": " "}), ("failed", "要先写这个话题做什么"))
        # 敏感词脱敏 was taken out (T947): the catalog says nothing of it, and an older page's choice of it is ignored.
        self.assertNotIn("redaction", model)
        self.assertNotIn("redaction", self.snap()["launch"]["preselect"])
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root5"))
        self.assertEqual(self.launch("op-b5", **{**base, "redaction": "on"})[0], "done")

    def test_the_topic_a_launch_opened_is_built_on_the_next_push(self):
        """2026-11-20 live (T576): the page waited over a minute for the topic it had just opened; the inbox now touches it."""
        model = self.snap()["launch"]["models"][0]
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root9"))
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        outbox = [{"seq": 1, "op_id": "op-l9", "kind": "launch", "topic_key": "", "project_key": "",
                   "payload": {"text": "看一眼", "model": model["key"], "effort": model["start_budget"], "workspace": "docs",
                               "run_mode": "direct", "redaction": "off"}}]
        sync.client.request = lambda method, path, body=None: {"items": outbox} if path.startswith("/sync/inbox") else {"ok": True}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            sync.inbox_once()
        record = json.loads((self.ctx.state_dir / "web" / "launches" / "op-l9.json").read_text())
        self.assertIn(record["topic_id"], sync.collector.dirty)

    def test_launch_with_project_key_joins_before_first_turn_and_updates_project(self):
        """Opening a topic directly under a project joins it idempotently before Turn 1 and pushes the updated project."""
        from covey.core import projects
        from covey.core.jobs import find_job_record
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            rec = projects.new_record(chat_id="oc_dm", name="网页改版", project_id="projlaunch01")
            projects.create(self.ctx.state_dir, rec)
            catalog = self.snap()["launch"]
            self.assertTrue(catalog["supports_project"])
            model = catalog["models"][0]
            sent = []
            self.app.messenger.create_and_send_card = mock.Mock(
                side_effect=lambda *a, **k: (sent.append(a[2]), ("card_p1", "om_root_p1"))[1],
            )
            state, words = self.launch("op-lp1", text="拆侧栏管家节点", model=model["key"],
                                       effort=model["start_budget"], project_key="projlaunch01")
            self.assertEqual(state, "done", words)
            self.assertRegex(words, r"已开 .*「拆侧栏管家节点」（归入专项「网页改版」）：直接开工")
            launch_rec = json.loads((self.ctx.state_dir / "web" / "launches" / "op-lp1.json").read_text())
            self.assertEqual(launch_rec["project_key"], "projlaunch01")
            self.assertTrue(launch_rec["joined"])
            topic_id = launch_rec["topic_id"]
            topic = json.loads((self.ctx.state_dir / "topics" / topic_id / "topic.json").read_text())
            self.assertEqual(topic["project"], {"id": "projlaunch01", "role": "thread"})
            updated = projects.read_record(self.ctx.state_dir, "projlaunch01")
            self.assertIn(topic_id, updated["threads"])
            self.assertEqual(updated["joins"][-1]["by"], "owner")
            self.assertEqual(find_job_record(self.ctx.state_dir, "web-op-lp1")["topic_id"], topic_id)
            # Re-running the same op_id is fully idempotent.
            self.assertEqual(
                self.launch("op-lp1", text="拆侧栏管家节点", model=model["key"],
                            effort=model["start_budget"], project_key="projlaunch01"),
                ("done", words),
            )
            self.assertEqual(len(sent), 1)
            # Sync inbox pushes the updated project immediately with the launch ack.
            with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
                sync = WebSync(self.app.runtime, self.env)
            pushed = []
            self.app.messenger.create_and_send_card = mock.Mock(return_value=("card_p2", "om_root_p2"))
            outbox = [{"seq": 2, "op_id": "op-lp2", "kind": "launch", "topic_key": "", "project_key": "",
                       "payload": {"text": "补一条专项任务", "model": model["key"], "effort": model["start_budget"],
                                   "work_mode": "", "project_key": "projlaunch01"}}]

            def fake_req(method, path, body=None):
                if path.startswith("/sync/inbox"):
                    return {"items": outbox}
                if path.startswith(("/sync/upsert", "/sync/ack")) and isinstance(body, dict):
                    pushed.extend(body.get("items") or [])
                return {"ok": True}

            sync.client.request = fake_req
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
                sync.inbox_once()
            self.assertTrue(any(it.get("type") == "project" and it.get("key") == "projlaunch01" for it in pushed))

    def test_launch_with_invalid_or_ended_project_key_fails_before_opening_topic(self):
        """Invalid, unknown, ended, or mid-flight cancelled projects fail explicitly without silently falling back to Butler."""
        from covey.core import projects
        from covey.core.state import write_json
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            done_rec = projects.new_record(chat_id="oc_dm", name="已做完专项", project_id="projdone0001")
            done_rec["state"] = projects.DONE
            projects.create(self.ctx.state_dir, done_rec)
            other_rec = projects.new_record(chat_id="oc_other", name="别处专项", project_id="projothr0001")
            projects.create(self.ctx.state_dir, other_rec)
            model = self.snap()["launch"]["models"][0]
            sent = []
            self.app.messenger.create_and_send_card = mock.Mock(
                side_effect=lambda *a, **k: (sent.append(a[2]), ("card_x", "om_root_x"))[1],
            )
            base = dict(text="测试专项校验", model=model["key"], effort=model["start_budget"])
            self.assertEqual(self.launch("op-lbad1", **base, project_key="bad id!"), ("failed", "目标专项编号格式不对"))
            self.assertEqual(self.launch("op-lbad2", **base, project_key="projmissing1"), ("failed", "目标专项不认识，或不在你的私聊里"))
            self.assertEqual(self.launch("op-lbad3", **base, project_key="projothr0001"), ("failed", "目标专项不认识，或不在你的私聊里"))
            self.assertEqual(self.launch("op-lbad4", **base, project_key="projdone0001"), ("failed", "目标专项已经结束，不能再直接开话题"))
            self.assertEqual(sent, [])  # Rejected before sending any Feishu topic card.
            # Mid-flight cancellation between validation and join keeps Turn 1 running and reports the fallback explicitly.
            mid_rec = projects.new_record(chat_id="oc_dm", name="中途取消专项", project_id="projmid00001")
            mid_rec["state"] = projects.CANCELLED
            projects.create(self.ctx.state_dir, mid_rec)
            from covey.app.web import web_launch
            plan = web_launch.plan_of(self.env, self.ctx, "oc_dm", base)
            write_json(web_launch.record_path(self.ctx.state_dir, "op-lmid1"), {
                "op_id": "op-lmid1", "chat_id": "oc_dm", "title": "测试专项校验", "why": "你在网页上开的",
                "plan": plan, "project_key": "projmid00001", "project_name": "中途取消专项", "files": [],
                "at": 1.0, "sequence": 0,
            })
            state, words = self.launch("op-lmid1", **base, project_key="projmid00001")
            self.assertEqual(state, "done")
            self.assertIn("目标专项已结束，已改为管家独立话题", words)
            mid_saved = json.loads(web_launch.record_path(self.ctx.state_dir, "op-lmid1").read_text())
            self.assertIs(mid_saved["joined"], False)

    # -- 网页换配置 (data contract v21, T616): the topic page's 工作区 · Harness · 模型 line is 🔁 换配置 ------------------------

    def opened(self, model, done=True):
        """A topic the page opened with ``model`` in 'docs', its first task done (else queued); (topic id, its topic.json path)."""
        from covey.core.jobs import find_job_record, upsert_job_record
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("card1", "om_root1"))
        state, words = self.launch("op-s0", text="整理账单", model=model["key"], effort=model["start_budget"], workspace="docs",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        job = find_job_record(self.ctx.state_dir, "web-op-s0")
        if done:
            upsert_job_record(self.ctx.state_dir, job["key"], status="done")
        topic = job["topic_id"]
        return topic, self.ctx.state_dir / "topics" / topic / "topic.json"

    def switch(self, topic, op_id="op-s1", **payload):
        """The page's ``switch``; the first task's job is no longer in the in-memory queue (it ran)."""
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            return self.ops.run({"kind": "switch", "op_id": op_id, "topic_key": topic, "payload": payload})

    def test_a_switch_from_the_page_rebinds_the_topic_and_says_so_in_feishu(self):
        from covey.app.web import web_switch
        models = self.snap()["launch"]["models"]
        first = models[0]
        other = next(m for m in models if m["key"] != first["key"])
        topic, path = self.opened(first)
        before = json.loads(path.read_text())
        config = web_switch.topic_config(before)
        self.assertEqual((config["model"], config["workspace"], config["run_mode"]), (first["key"], "docs", "direct"))
        replies = []
        for app in self.app.topics.apps.values():
            app.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append(a[2]))
        self.assertEqual(self.switch(topic, op_id="op-s9", **config), ("failed", "配置没有变化"))
        state, words = self.switch(topic, model=other["key"], effort=other["start_budget"], work_mode="", workspace="project",
                                   run_mode="direct", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertRegex(words, r"^已换配置：.* → .*；工作区 docs → project，下一句话起由新会话接着做$")
        after = json.loads(path.read_text())
        self.assertEqual((after["harness_id"], after["workspace_name"], after["binding_revision"]),
                         (other["harness"], "project", before.get("binding_revision", 1) + 1))
        self.assertEqual(len(replies), 1)
        self.assertIn("**已换配置**", replies[0])
        self.assertEqual(web_switch.topic_config(after)["model"].split(":")[0], other["harness"])

    def test_a_switch_says_so_in_feishu_after_the_pages_ack(self):
        """T1083 (2026-12-01): the rebind before the ack, the 已换配置 line in the topic's thread after it."""
        from covey.app import card_lanes
        models = self.snap()["launch"]["models"]
        first = models[0]
        other = next(m for m in models if m["key"] != first["key"])
        topic, path = self.opened(first)
        replies = []
        for app in self.app.topics.apps.values():
            app.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append(a[2]))
        with card_lanes.collecting() as later:
            state, words = self.switch(topic, op_id="op-s8", model=other["key"], effort=other["start_budget"], work_mode="",
                                       redaction="off")
        self.assertEqual((state, replies), ("done", []), words)
        self.assertEqual(json.loads(path.read_text())["harness_id"], other["harness"])
        card_lanes.run_follow_ups(later, self.app.runtime.log)
        self.assertEqual(len(replies), 1)
        self.assertIn("**已换配置**", replies[0])

    def test_a_switch_names_the_topics_device_and_never_moves_it_to_another(self):
        """T879: the page's 换配置 drew a 执行设备 choice it showed as testbox for a topic on this machine, and the switch dropped
        it in silence. ``config`` says where the topic works ("" for 本机, a device's alias), and a ``device`` other than that
        is refused, the topic unchanged; none or "" (the topic's own) is no change of place."""
        from covey.app.web import web_switch
        models = self.snap()["launch"]["models"]
        first = models[0]
        other = next(m for m in models if m["key"] != first["key"])
        topic, path = self.opened(first)
        before = json.loads(path.read_text())
        self.assertEqual(web_switch.topic_config(before)["device"], "")
        self.assertEqual(web_switch.topic_config({**before, "workdir": "gpu1:/home/me/work"})["device"], "gpu1")
        choice = dict(model=other["key"], effort=other["start_budget"], work_mode="", redaction="off")
        self.assertEqual(self.switch(topic, "op-d1", device="gpu1", **choice), ("failed", web_switch.DEVICE_FIXED))
        self.assertEqual(json.loads(path.read_text())["harness_id"], before["harness_id"])
        state, words = self.switch(topic, "op-d2", device="", **choice)
        self.assertEqual(state, "done", words)
        self.assertEqual(json.loads(path.read_text())["harness_id"], other["harness"])

    def test_a_switch_migrates_retired_or_disabled_harness_topic_and_clears_retired(self):
        models = self.snap()["launch"]["models"]
        target_model = models[0]
        topic, path = self.opened(target_model)
        replies = []
        for app in self.app.topics.apps.values():
            app.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append(a[2]))

        # 1) Retired Harness topic (e.g. legacy Harness removed from apps): switch migrates and clears retired.
        data = json.loads(path.read_text())
        data.update(harness_id="neeko", model="legacy-model", retired="harness")
        write_json(path, data)
        state, words = self.switch(topic, "op-ret-h", model=target_model["key"], effort=target_model["start_budget"],
                                   work_mode="", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertIn("Neeko", words)
        after = json.loads(path.read_text())
        self.assertEqual(after["harness_id"], target_model["harness"])
        self.assertNotIn("retired", after)
        self.assertEqual(after["switches"][-1]["from"]["harness_id"], "neeko")
        self.assertEqual(after["switches"][-1]["from"]["title"], "Neeko")

        # 2) Retired provider topic: switching to an active model clears retired.
        after.update(model="kiro-shared/claude-opus", retired="provider")
        write_json(path, after)
        state, words = self.switch(topic, "op-ret-p", model=target_model["key"], effort=target_model["start_budget"],
                                   work_mode="", redaction="off")
        self.assertEqual(state, "done", words)
        after = json.loads(path.read_text())
        self.assertNotIn("retired", after)

        # 3) Disabled (not retired) Harness not in apps: switch still migrates cleanly.
        after.update(harness_id="disabled-harness", model="some-model")
        write_json(path, after)
        state, words = self.switch(topic, "op-dis-h", model=target_model["key"], effort=target_model["start_budget"],
                                   work_mode="", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertEqual(json.loads(path.read_text())["harness_id"], target_model["harness"])

        # 4) Front-desk retired topic stays permanently refused.
        after = json.loads(path.read_text())
        after["retired"] = "desk"
        write_json(path, after)
        self.assertEqual(self.switch(topic, "op-ret-desk", model=target_model["key"], effort=target_model["start_budget"],
                                     work_mode="", redaction="off")[0], "failed")

    def repos_map(self):
        write_json(self.repos_file(), {"version": 1, "repos": [
            {"name": "covey", "path": str(self.root / "covey")}, {"name": "web", "path": str(self.root / "web"), "status": "readonly"}]})

    def same_config(self, path):
        from covey.app.web import web_switch
        config = web_switch.topic_config(json.loads(path.read_text()))
        return {key: config[key] for key in ("model", "effort", "work_mode")}

    def test_a_switch_sets_the_topics_repos_it_adds_changes_clears_or_leaves_them(self):
        """Seam W2 ↔ WEB (T870, data contract v43 §4 ``repos?``): ``repos`` sets the topic's repositories, checked as a new topic's
        are; repositories alone are a change (no rebind: the same binding_revision and session); ``[]`` clears them; a payload
        without ``repos`` leaves them as they are."""
        self.repos_map()
        model = self.snap()["launch"]["models"][0]
        topic, path = self.opened(model)
        replies = []
        for app in self.app.topics.apps.values():
            app.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append(a[2]))
        same, before = self.same_config(path), json.loads(path.read_text())
        # Added.
        self.assertEqual(self.switch(topic, "op-p1", **same, repos=[{"name": "covey", "mode": "write"}, {"name": "web", "mode": "read"}]),
                         ("done", "已换配置：仓库 无 → covey（改）、web，会话不变"))
        after = json.loads(path.read_text())
        self.assertEqual([(r["name"], r["mode"], r["source"], r["path"]) for r in after["repos"]],
                         [("covey", "write", "declared", str(self.root / "covey")), ("web", "read", "declared", str(self.root / "web"))])
        self.assertEqual((after.get("binding_revision"), after["harness_id"], after["model"]),
                         (before.get("binding_revision"), before["harness_id"], before["model"]))
        self.assertIn("covey（改）、web", replies[-1])  # Feishu's thread hears of it too.
        # Changed: the one kept keeps what it had (its worktree), with the mode asked; the other goes.
        data = json.loads(path.read_text())
        data["repos"][0]["worktree"] = "/wt/T1-x/covey"
        write_json(path, data)
        self.assertEqual(self.switch(topic, "op-p2", **same, repos=[{"name": "covey", "mode": "read"}]),
                         ("done", "已换配置：仓库 covey（改）、web → covey，会话不变"))
        self.assertEqual([(r["name"], r["mode"], r.get("worktree")) for r in json.loads(path.read_text())["repos"]],
                         [("covey", "read", "/wt/T1-x/covey")])
        self.assertEqual(self.switch(topic, "op-p3", **same, repos=[{"name": "covey", "mode": "read"}]), ("failed", "配置没有变化"))
        # Refused as a new topic's would be: nothing written.
        self.assertEqual(self.switch(topic, "op-p4", **same, repos=[{"name": "web", "mode": "write"}]),
                         ("failed", "仓库「web」只读，不能改；只读就把 mode 写成 read"))
        self.assertEqual(self.switch(topic, "op-p5", **same, repos=[{"name": "nope", "mode": "read"}]),
                         ("failed", "常用路径里没有「nope」，可选：covey、web"))
        self.assertEqual(self.switch(topic, "op-p6", **same, repos="covey")[0], "failed")
        self.assertEqual([r["name"] for r in json.loads(path.read_text())["repos"]], ["covey"])
        # Left out: a model change alone keeps them.
        other = next(m for m in self.snap()["launch"]["models"] if m["key"] != model["key"])
        state, words = self.switch(topic, "op-p7", model=other["key"], effort=other["start_budget"], work_mode="", redaction="off")
        self.assertEqual(state, "done", words)
        self.assertNotIn("仓库", words)
        moved = json.loads(path.read_text())
        self.assertEqual(([r["name"] for r in moved["repos"]], moved["binding_revision"]), (["covey"], before.get("binding_revision", 1) + 1))
        # With a model change: one rebind, one receipt.
        state, words = self.switch(topic, "op-p8", model=model["key"], effort=model["start_budget"], work_mode="", redaction="off",
                                   repos=[{"name": "covey", "mode": "write"}])
        self.assertEqual(state, "done", words)
        self.assertRegex(words, r"^已换配置：.* → .*；仓库 covey → covey（改），下一句话起由新会话接着做$")
        self.assertEqual(json.loads(path.read_text())["repos"][0]["mode"], "write")
        # Cleared.
        self.assertEqual(self.switch(topic, "op-p9", **self.same_config(path), repos=[]), ("done", "已换配置：仓库 covey（改） → 无，会话不变"))
        self.assertEqual(json.loads(path.read_text())["repos"], [])
        self.assertEqual(self.switch(topic, "op-pa", **self.same_config(path), repos=[]), ("failed", "配置没有变化"))

    def test_the_repos_a_page_sends_back_with_every_switch_are_not_checked_again_and_those_it_never_saw_stay(self):
        """The page sends the topic's repositories back with every switch (web/client/src/cv/launchRepos.ts switchPayload): one
        the map has frozen since, or never had, does not stop a model change; the entries past the REPOS_KEPT the page was
        shown are kept, worktree and all (T870 review)."""
        from covey.app.web.web_turns import REPOS_KEPT
        self.repos_map()
        model = self.snap()["launch"]["models"][0]
        topic, path = self.opened(model)
        data = json.loads(path.read_text())
        data["repos"] = [{"name": "covey", "path": str(self.root / "covey"), "mode": "write", "worktree": "/wt/T1-x/covey",
                          "source": "declared"},
                         {"name": "notes", "path": "/absolute/notes", "mode": "read", "source": "touched"},
                         *({"name": f"r{i}", "path": f"/absolute/r{i}", "mode": "read", "source": "touched"} for i in range(REPOS_KEPT))]
        write_json(path, data)
        raw = json.loads(self.repos_file().read_text())
        raw["repos"][0]["status"] = "frozen"  # covey, frozen on the settings page since the topic took it to write.
        write_json(self.repos_file(), raw)
        sent = [{"name": r["name"], "mode": r["mode"]} for r in data["repos"][:REPOS_KEPT]]  # What the page was shown.
        other = next(m for m in self.snap()["launch"]["models"] if m["key"] != model["key"])
        state, words = self.switch(topic, "op-k1", model=other["key"], effort=other["start_budget"], work_mode="", redaction="off",
                                   repos=sent)
        self.assertEqual(state, "done", words)
        self.assertNotIn("仓库", words)
        self.assertEqual(json.loads(path.read_text())["repos"], data["repos"])  # Nothing of them changed, the unseen two too.
        # One taken out on the page: it goes; the two it never saw stay, after the ones it sent.
        state, words = self.switch(topic, "op-k2", **self.same_config(path), repos=[r for r in sent if r["name"] != "notes"])
        self.assertEqual(state, "done", words)
        names = [r["name"] for r in json.loads(path.read_text())["repos"]]
        self.assertEqual(names, ["covey", *(f"r{i}" for i in range(REPOS_KEPT))])
        self.assertEqual(json.loads(path.read_text())["repos"][0]["worktree"], "/wt/T1-x/covey")
        # Writing to it again once it was made read only: checked, refused.
        sent = [{"name": "covey", "mode": "read"}, *({"name": f"r{i}", "mode": "read"} for i in range(REPOS_KEPT - 1))]
        self.assertEqual(self.switch(topic, "op-k3", **self.same_config(path), repos=sent)[0], "done")
        self.assertEqual(self.switch(topic, "op-k4", **self.same_config(path), repos=[{"name": "covey", "mode": "write"}, *sent[1:]]),
                         ("failed", "仓库「covey」已冻结，不能改；只读就把 mode 写成 read"))

    def test_a_switch_of_the_repos_alone_waits_for_the_running_task_too(self):
        self.repos_map()
        model = self.snap()["launch"]["models"][0]
        topic, path = self.opened(model, done=False)
        state, words = self.switch(topic, "op-q1", **self.same_config(path), repos=[{"name": "covey", "mode": "read"}])
        self.assertEqual(state, "failed")
        self.assertIn("还有任务在排队或执行，请先停止", words)
        self.assertNotIn("repos", json.loads(path.read_text()))

    def test_a_switch_is_refused_while_a_task_runs_for_a_new_worktree_and_for_choices_not_offered(self):
        model = self.snap()["launch"]["models"][0]
        topic, _ = self.opened(model, done=False)
        base = dict(model=model["key"], effort=model["start_budget"], workspace="docs", run_mode="direct", redaction="off")
        self.assertEqual(self.switch(topic, "op-r1", **{**base, "run_mode": "worktree"}), ("failed", web_switch_words.WORKTREE_ON_CARD))
        self.assertEqual(self.switch(topic, "op-r2", **{**base, "model": "nope:none"}), ("failed", "这个模型已不在可选目录中，请重新选"))
        self.assertEqual(self.switch(topic, "op-r3", **{**base, "workspace": "elsewhere"}), ("failed", "没有登记工作区「elsewhere」，请重新选"))
        self.assertEqual(self.switch("f" * 32, "op-r4", **base)[0], "failed")
        state, words = self.switch(topic, "op-r5", **{**base, "workspace": "project"})
        self.assertEqual(state, "failed")
        self.assertIn("还有任务在排队或执行，请先停止", words)
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=False):
            self.assertEqual(self.switch(topic, "op-r6", **base), ("failed", "只有机器人的使用者能换配置"))


class DevicesPageTest(SettingsCase):
    """F1 (T930 第 7 节): the 设置 page's 设备 tab with devices on, even without nodes: devices.json and the node registry as one row a
    machine; 添加 checked first (off the inbox), 改, 移除 (records kept, the node revoked), 体检; and 常用路径 on a device."""

    def setUp(self):
        super().setUp()
        from covey.app.web import web_panels
        from covey.core import devices
        self.devices, self.panels = devices, web_panels
        self.file = Path(self.root) / "devices.json"
        self.file.write_text(json.dumps({"schema": 1, "devices": {
            "macmini": {"title": "Mac mini", "ssh": {"host": "me@mac", "options": ["-p", "22"]}, "access": "write", "note": "构建"},
            "testbox": {"title": "testbox", "ssh": {"host": "tb"}, "harnesses": ["claude"]}}}))
        patcher = mock.patch.dict(os.environ, {"COVEY_DEVICES": "1", "COVEY_DEVICES_FILE": str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.started = []
        start = mock.patch.object(web_panels, "_start", side_effect=lambda start, work, name: self.started.append(work))
        start.start()
        self.addCleanup(start.stop)
        self.raw = lambda: json.loads(self.file.read_text())

    op = WebSettingsTest.op

    def checked(self, ok=True, text="体检通过"):
        return mock.patch("covey.core.device_probe.checkup", return_value=SimpleNamespace(ok=ok, explain=lambda: text))

    def test_the_tab_shows_with_devices_on_and_joins_devices_json_and_the_nodes_by_alias(self):
        from covey.core import nodes
        state = self.ctx.state_dir
        write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": {"local": {"title": "本机"}, "macmini": {"title": "mac"},
                                                                                     "nas": {"title": "NAS"}}})
        for alias in ("local", "macmini", "nas"):
            nodes.write_link(state, alias, connected=True, heard=time.time())
        write_json(self.devices.device_dir(state, "macmini") / "health.json", {"at": time.time() - 120, "ok": True})
        write_json(self.devices.device_dir(state, "testbox") / "health.json", {"at": time.time(), "ok": False, "error": "Unreachable"})
        write_json(self.devices.device_dir(state, "macmini") / "profile.json",
                   {"check": {"at": time.time(), "ok": True, "text": "macmini 体检通过", "steps": 3}})
        data = self.snap()
        self.assertIn("设备", [t["label"] for t in data["tabs"]])  # No COVEY_NODE_LISTEN: shown for the devices.
        page = data["nodes"]
        rows = {row["alias"]: row for row in page["rows"]}
        self.assertEqual(list(rows), ["local", "macmini", "nas", "testbox"])
        mac = rows["macmini"]
        self.assertEqual((mac["title"], mac["note"], mac["access"], mac["ssh"], mac["runs"], mac["listed"]),
                         ("Mac mini", "构建", "write", "-p 22 me@mac", True, True))
        self.assertEqual(mac["link"]["state"], "ok")
        self.assertIn("在线", mac["link"]["text"])
        self.assertEqual((mac["check"]["ok"], mac["check"]["steps"]), (True, 3))
        self.assertIsNotNone(mac["node"])
        self.assertEqual(set(mac["node"]), {"dot", "line", "grey", "now", "trend"})  # v50: the charts' numbers.
        self.assertIsNone(mac["node"]["now"])  # No sample yet.
        self.assertEqual((len(mac["node"]["trend"]["h1"]["cpu"]), len(mac["node"]["trend"]["d1"]["mem"])), (60, 144))
        self.assertEqual((rows["testbox"]["link"]["state"], rows["testbox"]["access"], rows["testbox"]["node"]), ("down", "", None))
        self.assertIn("ssh 连不上", rows["testbox"]["link"]["text"])
        self.assertEqual((rows["nas"]["listed"], rows["nas"]["title"], rows["nas"]["link"]), (False, "NAS", None))
        self.assertTrue(rows["local"]["local"])
        self.assertEqual(page["summary"], "3 台设备 · 可写 1 台 · 监控在线 3 台")
        self.assertTrue(page["can_add_device"])
        self.assertEqual([i["alias"] for i in page["items"]], ["local", "macmini", "nas"])  # An older page's rows stay.
        self.assertEqual(data["repos"]["devices"], [{"alias": "macmini", "title": "Mac mini", "access": "write"},
                                                    {"alias": "testbox", "title": "testbox", "access": ""}])

    def test_a_device_is_added_only_after_its_checkup_passed_read_only_by_default(self):
        self.assertIn("正在检测 box1", self.op(what="device_add", name="box1", title="盒子", ssh="me@box1 -p 2222", note="跑数据")[1])
        self.assertNotIn("box1", self.raw()["devices"])  # Not before the 体检.
        self.assertEqual(self.panels.read_checks(self.ctx.state_dir)["box1"]["state"], "checking")
        self.assertEqual(self.snap()["nodes"]["adding"], [{"alias": "box1", "state": "checking", "message": ""}])
        with self.checked(ok=False, text="连不上 box1：x"):
            self.started.pop()()
        self.assertNotIn("box1", self.raw()["devices"])
        self.assertEqual(self.snap()["nodes"]["adding"][0]["state"], "failed")
        self.op(what="device_add", name="box1", ssh="me@box1 -p 2222", note="跑数据")
        with self.checked() as checkup:
            self.started.pop()()
        config = checkup.call_args.args[0]
        self.assertEqual(config.devices["box1"].host, "me@box1")  # Checked as it will be written, before it is.
        self.assertEqual(self.raw()["devices"]["box1"], {"title": "box1", "access": "read", "note": "跑数据",
                                                         "ssh": {"host": "me@box1", "options": ["-p", "2222"]}})
        self.assertEqual(self.snap()["nodes"]["adding"], [])
        self.assertIn("testbox", self.raw()["devices"])  # The others as they were.
        self.assertEqual(self.raw()["devices"]["testbox"]["harnesses"], ["claude"])
        for payload, why in (({"name": "1box"}, "名字只用小写字母"), ({"name": "macmini"}, "已经有 macmini"),
                             ({"name": "b2", "ssh": "-oProxyCommand=sh me@x"}, "本机执行命令"), ({"name": "b2", "access": "all"}, "write 或 read"),
                             ({"name": "b2", "note": "两\n行"}, "一行"), ({"name": "b2", "ssh": "pw@x", "password": "x"}, None)):
            if why is None:
                continue
            state, words = self.op(what="device_add", **payload)
            self.assertEqual(state, "failed", payload)
            self.assertIn(why, words)

    def test_a_machine_without_ssh_is_written_at_once_as_only_watched(self):
        self.assertEqual(self.op(what="device_add", name="nas", title="NAS"), ("done", "已添加设备：nas（未填 SSH，仅支持监控）"))
        self.assertEqual(self.raw()["devices"]["nas"], {"title": "NAS", "access": "read"})
        self.assertEqual(self.started, [])
        row = next(r for r in self.snap()["nodes"]["rows"] if r["alias"] == "nas")
        self.assertEqual((row["runs"], row["listed"], row["link"]), (False, True, None))
        self.assertEqual(self.op(what="device_check", alias="nas"), ("failed", "nas 未配置 SSH，仅支持状态查看，无法检测"))

    def test_a_device_is_changed_checked_and_removed_with_its_records_kept_and_its_node_revoked(self):
        from covey.core import nodes
        state = self.ctx.state_dir
        self.assertEqual(self.op(what="device_set", alias="testbox", access="read", note="同事的机器"), ("done", "已改 testbox：用途、可写还是只读"))
        self.assertEqual(self.raw()["devices"]["testbox"], {"title": "testbox", "ssh": {"host": "tb"}, "harnesses": ["claude"],
                                                            "access": "read", "note": "同事的机器"})
        self.assertEqual(self.op(what="device_set", alias="testbox", ssh="me@tb2 -p 23")[0], "done")
        self.assertEqual(self.raw()["devices"]["testbox"]["ssh"], {"host": "me@tb2", "options": ["-p", "23"]})
        self.assertEqual(self.op(what="device_set", alias="testbox", note="")[0], "done")
        self.assertNotIn("note", self.raw()["devices"]["testbox"])
        self.assertEqual(self.op(what="device_set", alias="nope", note="x"), ("failed", "设备名单里没有 nope"))
        self.assertEqual(self.op(what="device_set", alias="testbox"), ("failed", "没有要改的项"))
        self.assertIn("正在检测 macmini", self.op(what="device_check", alias="macmini")[1])
        self.assertEqual(self.op(what="device_check", alias="macmini"), ("done", "macmini 正在连接检测中"))
        with self.checked(text="macmini 体检通过：…"):
            self.started.pop()()
        self.assertEqual(self.panels.read_checks(state)["macmini"]["state"], "done")
        write_json(self.devices.device_dir(state, "testbox") / "profile.json", {"check": {"at": 1.0, "ok": True}})
        write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": {"local": {}, "testbox": {"title": "tb"}}})
        with mock.patch.object(nodes, "revoke", return_value=True) as revoked:
            self.assertEqual(self.op(what="device_remove", alias="testbox"),
                             ("done", "testbox：已从设备名单去掉，撤销了它的监控节点；它的记录留着"))
        revoked.assert_called_once_with(state, "testbox")
        self.assertNotIn("testbox", self.raw()["devices"])
        self.assertTrue((self.devices.device_dir(state, "testbox") / "profile.json").exists())
        write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": {"local": {}}})  # Revoked by now.
        self.assertEqual(self.op(what="device_remove", alias="testbox"), ("failed", "testbox 已经不在了"))

    def test_a_bad_file_is_never_written_over(self):
        self.file.write_text("{not json")
        self.assertEqual(self.op(what="device_set", alias="macmini", note="x")[0], "failed")
        self.assertEqual(self.file.read_text(), "{not json")
        page = self.snap()["nodes"]
        self.assertIn("error", page)

    def test_a_path_on_a_device_is_checked_there_and_kept_as_alias_and_path(self):
        from covey.core import devices
        with mock.patch.object(devices, "inspect_dir", return_value=("ok", "git", "")) as inspected:
            self.assertEqual(self.op(what="repos_add", path="/srv/proj", device="macmini", note="远端"),
                             ("done", "已加入常用路径：proj（设备 macmini 上的仓库）"))
        self.assertEqual(inspected.call_args.args[1:3], ("macmini", "/srv/proj"))
        with mock.patch.object(devices, "inspect_dir", return_value=("ok", "dir", "")):
            self.assertEqual(self.op(what="repos_add", path="testbox:/srv/proj")[1], "已加入常用路径：proj-testbox（设备 testbox 上的目录）")
        with mock.patch.object(devices, "inspect_dir", return_value=("offline", "", "设备 macmini 没有答复（连接超时）")):
            self.assertEqual(self.op(what="repos_add", path="/srv/other", device="macmini"), ("failed", "设备 macmini 没有答复（连接超时）"))
        found = {repo.name: repo for repo in repomap.read(self.ctx.state_dir)}
        self.assertEqual((found["proj"].path, found["proj"].device, found["proj"].kind, found["proj"].write_mode),
                         ("macmini:/srv/proj", "macmini", "git", "inplace"))
        item = next(i for i in self.snap()["repos"]["items"] if i["name"] == "proj")
        self.assertEqual((item["device"], item["kind"], item["tail"]), ("macmini", "git", "/srv/proj"))
        self.assertEqual(self.op(what="repos_set", name="proj", write_mode="worktree"), ("failed", "目录和设备上的路径只能原地改"))


class HomeSettingsTest(SettingsCase):
    """数据约定 v52: the home block of the 设置 item, the ``home_files`` item and the page's four changes of the home, through
    Ops.run as the page's ``settings`` operation is done."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.ctx.default_workdir)

    def op(self, op_id="op1", **payload):
        access = self.app.runtime.access
        with mock.patch.object(access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": op_id, "payload": payload})

    def sha(self, name="AGENTS.md"):
        from covey.core.home_files import digest
        path = self.home / name
        return digest(path.read_bytes()) if path.exists() else ""

    def test_the_home_block_says_where_and_what_kind_with_home_json_and_never_agents_text(self):
        (self.home / "AGENTS.md").write_text("# 这台机器上怎么干活\n")
        block = self.snap()["home"]
        self.assertEqual((block["path"], block["kind"]), (str(self.home), "adopted"))
        self.assertEqual(block["config"]["configured"], False)
        self.assertEqual(set(block), {"path", "kind", "free", "config", "agents", "ignore", "skills", "switch", "can"})
        self.assertEqual(block["agents"]["claude"], "absent")
        self.assertIsNone(block["agents"]["rules"])
        self.assertNotIn("text", block["agents"])
        self.assertIsNone(block["switch"])
        self.assertEqual(block["can"], {"switch": False, "edit": True})
        files = self.web.home_files()
        self.assertEqual(files["agents"]["text"], "# 这台机器上怎么干活\n")
        self.assertIsNone(files["agents"]["own"])

    def test_home_config_checks_the_templates_and_writes_home_json(self):
        from covey.core import home as homes
        state, done = self.ops.web_settings, self.op(what="home_config", runs_template="{home}/runs/{date}-T{no}/{run}",
                                                     cache_env=True)
        self.assertEqual(done, ("done", "已配好产物目录"))
        config = homes.read(self.ctx.state_dir)
        self.assertEqual((config.runs_template, config.cache_env), ("{home}/runs/{date}-T{no}/{run}", True))
        self.assertTrue(self.snap()["home"]["config"]["configured"])
        state_, words = self.op(what="home_config", runs_template="/tmp/{run}")
        self.assertEqual(state_, "failed")
        self.assertIn("{home}/", words)
        self.assertEqual(homes.read(self.ctx.state_dir).runs_template, "{home}/runs/{date}-T{no}/{run}")
        self.assertEqual(self.op(what="home_config", run_scope="turn"), ("done", "已保存产物目录设置"))
        self.assertIsNotNone(state)

    def test_a_save_writes_the_file_keeps_the_old_one_and_the_item_has_the_outcome(self):
        (self.home / "AGENTS.md").write_text("# 一\n")
        self.assertEqual(self.op(what="home_file_save", file="AGENTS.md", base_sha=self.sha(), text="# 二\n"),
                         ("done", "已保存 AGENTS.md（对之后新开的话题生效）"))
        self.assertEqual((self.home / "AGENTS.md").read_text(), "# 二\n")
        files = self.web.home_files()
        self.assertEqual(files["result"], {**files["result"], "op": "op1", "file": "AGENTS.md", "ok": True, "conflict": False,
                                           "sha": self.sha()})
        self.assertEqual(len(files["snapshots"]["AGENTS.md"]), 1)
        self.assertEqual(files["history"][0]["op"], "save")
        name = files["snapshots"]["AGENTS.md"][0]["name"]
        self.assertEqual(self.op("op2", what="home_file_restore", file="AGENTS.md", snapshot=name, base_sha=self.sha())[0], "done")
        self.assertEqual((self.home / "AGENTS.md").read_text(), "# 一\n")
        self.assertEqual(self.web.home_files()["result"]["op"], "op2")

    def test_v55_home_snapshot_peek_reads_a_snapshots_text_into_the_item_alone(self):
        """历史 (v55): a snapshot's text is read only when the page asks (``home_snapshot_peek``), kept in ``home_files.shots`` (the
        latest SHOTS_KEPT), never in the 设置 item; its ack waits for the ``home_files`` item alone; nothing is written."""
        (self.home / "AGENTS.md").write_text("# 一\n")
        self.assertEqual(self.web.home_files()["shots"], {})
        names = []
        for n in range(4):
            self.assertEqual(self.op(f"s{n}", what="home_file_save", file="AGENTS.md", base_sha=self.sha(), text=f"# 版 {n}\n")[0], "done")
            names.append(next(s["name"] for s in self.web.home_files()["snapshots"]["AGENTS.md"] if s["name"] not in names))
        before = (self.home / "AGENTS.md").read_text()
        state, words = self.op(what="home_snapshot_peek", file="AGENTS.md", snapshot=names[0])
        self.assertEqual(state, "done", words)
        shot = self.web.home_files()["shots"][f"AGENTS.md/{names[0]}"]
        self.assertEqual((shot["text"], shot["file"], shot["name"]), ("# 一\n", "AGENTS.md", names[0]))
        self.assertEqual((self.home / "AGENTS.md").read_text(), before)
        self.assertNotIn("shots", json.dumps(self.snap()["home"]))
        for name in names[1:]:
            self.assertEqual(self.op(what="home_snapshot_peek", file="AGENTS.md", snapshot=name)[0], "done")
        self.assertEqual(list(self.web.home_files()["shots"]), [f"AGENTS.md/{name}" for name in names[1:]])
        self.assertEqual(self.op(what="home_snapshot_peek", file="AGENTS.md", snapshot="20990101-000000-deadbeef.md")[0], "failed")
        self.assertEqual(self.op(what="home_snapshot_peek", file="CLAUDE.md", snapshot=names[0])[0], "failed")
        self.assertEqual(self.op(what="home_snapshot_peek", file="AGENTS.md", snapshot="../x.md")[0], "failed")
        self.assertEqual(web_settings.parts_of({"what": "home_snapshot_peek"}), frozenset())
        self.assertIn("home_snapshot_peek", web_settings.HOME_FILES_WHATS)

    def test_a_conflict_writes_nothing_and_the_item_has_the_disks_text(self):
        (self.home / "AGENTS.md").write_text("# 一\n")
        opened = self.sha()
        (self.home / "AGENTS.md").write_text("# 终端里改的\n")
        state, words = self.op(what="home_file_save", file="AGENTS.md", base_sha=opened, text="# 网页\n")
        self.assertEqual(state, "failed")
        self.assertIn("没有覆盖", words)
        files = self.web.home_files()
        self.assertEqual((files["agents"]["text"], files["agents"]["sha"]), ("# 终端里改的\n", self.sha()))
        self.assertEqual((files["result"]["conflict"], files["result"]["sha"], files["result"]["ok"]), (True, self.sha(), False))

    def test_the_item_goes_up_before_the_ack_of_a_save_and_on_its_own_otherwise(self):
        (self.home / "AGENTS.md").write_text("# 一\n")
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        calls, outbox = [], [{"seq": 1, "op_id": "op-9", "kind": "settings", "topic_key": "", "project_key": "",
                              "payload": {"what": "home_file_save", "file": "AGENTS.md", "base_sha": self.sha(), "text": "# 二\n"}}]

        def request(method, path, body=None):
            calls.append((path.split("?")[0], body))
            return {"items": outbox} if path.startswith("/sync/inbox") else {"ok": True}
        sync.client.request = request
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            sync.inbox_once()
        paths = [path for path, _ in calls]
        self.assertEqual(paths, ["/sync/inbox", "/sync/upsert", "/sync/upsert", "/sync/ack"])
        settings_item, = calls[1][1]["items"]
        files_item, = calls[2][1]["items"]
        self.assertEqual((settings_item["key"], files_item["key"]), ("settings", "home_files"))
        self.assertEqual(settings_item["data"]["home"]["agents"]["sha"], self.sha())
        self.assertEqual((files_item["data"]["agents"]["text"], files_item["data"]["result"]["op"]), ("# 二\n", "op-9"))
        calls.clear()
        self.assertEqual(sync.push_home_files(), 0)  # Nothing moved since.
        self.assertEqual(sync.push_home_files(full=True), 0)  # The same hash: not posted again.
        sync.ops.web_settings.home_moved()
        (self.home / "AGENTS.md").write_text("# 终端里改成三\n")
        self.assertTrue(sync.home_files_due())
        for _ in range(300):
            if not sync.home_files_running:
                break
            time.sleep(0.01)
        self.assertEqual([path for path, _ in calls], ["/sync/upsert"])
        self.assertEqual(calls[0][1]["items"][0]["data"]["agents"]["text"], "# 终端里改成三\n")

    def test_a_home_covey_made_takes_the_owners_part_alone(self):
        from covey.core import home as homes
        homes.seed_home(self.home)
        files = self.web.home_files()
        self.assertEqual(files["agents"]["own"], homes.OWN)
        self.assertEqual(self.snap()["home"]["kind"], "seeded")
        state, words = self.op(what="home_file_save", file="AGENTS.md", base_sha=self.sha(), own=homes.OWN + "- 先给结论\n")
        self.assertEqual(state, "done")
        self.assertIn("CLAUDE.md 已同步", words)
        self.assertEqual((self.home / "AGENTS.md").read_text(), homes.RULES + homes.OWN + "- 先给结论\n")
        self.assertEqual(self.op(what="home_file_save", file="AGENTS.md", base_sha=self.sha(), text="# 全换\n")[0], "failed")

    def test_repo_rules_peek_reads_a_local_repositorys_first_lines_and_never_a_devices(self):
        repo = self.root / "peeked"
        (repo / ".git").mkdir(parents=True)
        (repo / "AGENTS.md").write_text("".join(f"规矩 {n}\n" for n in range(80)))
        repomap.write(self.ctx.state_dir, [repomap.Repo(name="peeked", path=str(repo)),
                                           repomap.Repo(name="far", path="gpu-a:/srv/code", device="gpu-a", write_mode="inplace")])
        self.assertEqual(self.op(what="repo_rules_peek", name="peeked"), ("done", "已读 peeked 的 AGENTS.md 前 60 行"))
        peek = self.web.home_files()["peek"]["peeked"]
        self.assertEqual((peek["lines"], len(peek["head"].splitlines()), peek["file"]), (80, 60, "AGENTS.md"))
        state, words = self.op(what="repo_rules_peek", name="far")
        self.assertEqual(state, "failed")
        self.assertIn("网页不读远端文件", words)
        self.assertEqual(self.op(what="repo_rules_peek", name="nope")[0], "failed")

    def test_v54_home_set_is_recorded_before_its_receipt_and_moves_on_only_after_it(self):
        """换主目录 (app/launch/home_switch.py): the page's ``home_set`` is checked and written as ``queued`` while the operation is done; the
        restart's steps start only in its follow-up, after the receipt (rule 6). The home block's ``switch`` follows the record."""
        from covey.app import card_lanes
        from covey.app.launch import home_switch
        from covey.core import home as homes, home_switch as records
        target = self.root / "team-home"
        passed = homes.Check(True, [{"key": "absolute", "ok": True, "words": ""}], dict(homes.NO_FACTS))
        with mock.patch.object(home_switch, "can_switch", return_value=True), \
                mock.patch.object(home_switch, "check", return_value=passed):
            self.assertEqual(self.op(what="home_check", path=str(target)), ("done", "检查通过"))
            block = self.snap()["home"]
            self.assertEqual((block["switch"]["state"], block["switch"]["check"]["ok"]), ("checked", True))
            self.assertTrue(block["can"]["switch"])
            with card_lanes.collecting() as later:
                state, words = self.op(what="home_set", path=str(target), mode="seed")
            self.assertEqual(state, "done", words)
            self.assertIn("在跑的话题留在原目录跑完", words)
            found = records.read(self.ctx.state_dir)
            self.assertEqual((found["state"], found["to"], found["op"], found["chat"]), ("queued", str(target), "op1", "oc_dm"))
            self.assertEqual(len(later), 1, "the next step waits for the receipt")
            self.assertEqual(self.snap()["home"]["switch"]["state"], "queued")
            card_lanes.run_follow_ups(later, lambda text: None)
            self.assertEqual(records.read(self.ctx.state_dir)["state"], "waiting")
            self.assertEqual(self.op(what="home_set", path=str(target), mode="seed")[0], "failed")
            self.assertEqual(self.op(what="home_switch_cancel", id=found["id"]), ("done", "已取消，主目录没换"))
        self.assertEqual(self.snap()["home"]["switch"]["state"], "cancelled")
        self.assertFalse(self.snap()["home"]["can"]["switch"], "not run by a Manager here")
        state, words = self.op(what="home_set", path=str(target), mode="seed")
        self.assertEqual(state, "failed")
        self.assertIn("不是由服务托管", words)

    def test_only_the_owner_and_only_these_whats(self):
        self.assertIn("home_file_save", web_settings.CHANGES)
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=False):
            state, words = self.op(what="home_config", cache_env=True)
        self.assertEqual((state, words), ("failed", web_settings.OWNER_ONLY))


class RoleRulesTest(SettingsCase):
    """数据约定 v57: the ``home_files`` item's ``roles`` (app/memory/rule_layers.py) and the page's three changes of the owner's additions
    to the butler's and the lead's rules (core/role_rules.py), through Ops.run as the page's ``settings`` operation is done."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.ctx.default_workdir)
        self.state = Path(self.ctx.state_dir)

    def op(self, op_id="op1", **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": op_id, "payload": payload})

    def roles(self):
        return self.web.home_files()["roles"]

    def test_the_item_has_each_roles_rules_read_only_its_addition_and_the_layers_of_a_turn(self):
        from covey.app.project.project_lead import lead_rules
        from covey.app.prompts import butler_rules
        (self.home / "AGENTS.md").write_text("# 这台机器上怎么干活\n")
        roles = self.roles()
        self.assertEqual(roles["limit"], role_rules.LIMIT)
        self.assertEqual(roles["butler"]["default"]["text"], butler_rules())
        self.assertTrue(roles["lead"]["default"]["text"].startswith(lead_rules(None).split("\n")[0]))
        self.assertEqual(roles["lead"]["added"], {"text": "", "chars": 0, "sha": "", "said": 0,
                                                  "head": len(role_rules.HEADS["lead"] + role_rules.NOTE) + 2})
        self.assertEqual([turn["role"] for turn in roles["turns"]], ["butler", "lead", "topic"])
        topic = roles["turns"][2]
        self.assertEqual([layer["key"] for layer in topic["layers"]], ["covey", "home", "memory"], "a topic has no role's rules")
        self.assertEqual(topic["layers"][1]["chars"], len("# 这台机器上怎么干活\n"))
        lead = roles["turns"][1]
        self.assertEqual([layer["key"] for layer in lead["layers"]], ["covey", "home", "role", "mine", "memory"])
        self.assertEqual(lead["total"], sum(layer["chars"] or 0 for layer in lead["layers"]))
        self.assertNotIn("roles", json.dumps(self.snap()["home"]), "never in the 设置 item")

    def test_a_save_is_said_after_the_role_s_rules_and_reset_and_restore_go_through_history(self):
        state, words = self.op(what="role_rule_save", role="lead", text="- 估工期给区间。\n", base_sha="")
        self.assertEqual((state, words), ("done", "已保存负责人的追加（9 字），负责人下一轮起照着做"))
        lead = self.roles()["lead"]
        self.assertEqual((lead["added"]["text"], lead["added"]["sha"]), ("- 估工期给区间。", role_rules.sha("- 估工期给区间。")))
        mine = next(layer for layer in self.roles()["turns"][1]["layers"] if layer["key"] == "mine")
        self.assertEqual(mine["chars"], len(role_rules.block(self.state, "lead")) + 1)
        self.assertEqual(mine["chars"], lead["added"]["head"] + lead["added"]["chars"], "the page counts a draft the same way")
        self.assertEqual(self.roles()["butler"]["added"]["text"], "", "one role's addition is not the other's")
        self.assertEqual(self.op(what="role_rule_save", role="lead", text="- 估工期给区间。", base_sha=lead["added"]["sha"]),
                         ("done", "负责人的追加没有改动"))
        self.assertEqual(self.op(what="role_rule_reset", role="lead", base_sha=lead["added"]["sha"]),
                         ("done", "已恢复负责人的默认规则，原来的追加存进了历史"))
        self.assertFalse(role_rules.path(self.state, "lead").exists())
        kept = self.roles()["lead"]["history"]
        self.assertEqual([(row["text"], row["chars"]) for row in kept], [("- 估工期给区间。", 9)])
        self.assertEqual(self.op(what="role_rule_restore", role="lead", name=kept[0]["name"], base_sha="")[0], "done")
        self.assertEqual(role_rules.read(self.state, "lead"), "- 估工期给区间。")
        self.assertEqual(self.op(what="role_rule_restore", role="lead", name="../lead.md", base_sha=role_rules.sha("- 估工期给区间。"))[0],
                         "failed")

    def test_a_save_on_an_addition_changed_elsewhere_writes_nothing(self):
        self.op(what="role_rule_save", role="butler", text="- 先报结论。", base_sha="")
        opened = self.roles()["butler"]["added"]["sha"]
        role_rules.path(self.state, "butler").write_text("- 终端里改的。\n")
        state, words = self.op(what="role_rule_save", role="butler", text="- 网页上改的。", base_sha=opened)
        self.assertEqual(state, "failed")
        self.assertIn("别处改过", words)
        self.assertEqual(self.roles()["butler"]["added"]["text"], "- 终端里改的。", "the item has the disk's text")

    def test_the_shape_is_checked_and_only_the_owner_changes_it(self):
        for payload in ({"role": "topic", "text": "x", "base_sha": ""}, {"role": "lead", "text": 3, "base_sha": ""},
                        {"role": "lead", "text": "x", "base_sha": "abc"}, {"role": "lead", "text": "字" * (role_rules.LIMIT + 1), "base_sha": ""}):
            self.assertEqual(self.op(what="role_rule_save", **payload)[0], "failed", payload)
        self.assertFalse(role_rules.path(self.state, "lead").exists())
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=False):
            self.assertEqual(self.op(what="role_rule_reset", role="lead", base_sha=""), ("failed", web_settings.OWNER_ONLY))
        for what in ("role_rule_save", "role_rule_reset", "role_rule_restore"):
            self.assertIn(what, web_settings.CHANGES)
            self.assertIn(what, web_settings.HOME_FILES_WHATS)
            self.assertEqual(web_settings.parts_of({"what": what}), frozenset())

    def test_an_addition_or_its_history_changed_moves_the_items_stamps(self):
        before = self.web.home_files_stamps()
        role_rules.save(self.state, "butler", "- 先报结论。")
        moved = self.web.home_files_stamps()
        self.assertNotEqual(moved, before)
        role_rules.save(self.state, "butler", "- 先报结论，再说依据。")
        self.assertNotEqual(self.web.home_files_stamps(), moved)


class StampCoverageTest(SettingsCase):
    """T907 W2-D 包 E, gate G5: every state file ``snapshot`` reads is a source of ``stamps`` (the page's settings are pushed again within
    a second of a change), and a change of the nodes, the 代答 or the 新话题 choices moves the stamps."""

    def setUp(self):
        super().setUp()
        from covey.core import nodes, proxy as proxy_records
        state = self.ctx.state_dir
        self.state = Path(state)
        repomap_dir = Path(self.work)
        (repomap_dir / ".git").mkdir(exist_ok=True)
        write_json(repomap.path(state), {"schema": 1, "repos": {"project": {"path": str(repomap_dir)}}})
        write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": {"local": {"title": "本机"}, "box": {"title": "盒子"}}})
        for alias in ("local", "box"):
            nodes.write_link(state, alias, connected=True, heard=time.time())
            write_json(nodes.node_dir(state, alias) / "latest.json", {"t": time.time(), "got": time.time()})
        write_json(proxy_records.proxy_dir(state) / "settings.json", {"enabled": True, "group_name": "代答群"})
        proxy_records.write_contact(state, {"key": "k1", "name": "甲", "kind": "p2p", "added_at": 1.0})
        self.fake_panel = SimpleNamespace(
            proxy=SimpleNamespace(settings=lambda ctx: {**proxy_records.read_settings(ctx.state_dir), "user_profile": "me"},
                                  topics=self.app.topics, web_login=SimpleNamespace(login_seen=(True, 1.0)),
                                  web=SimpleNamespace(problems=lambda ctx, found: [])),
            current=lambda found, choices: None)
        from covey.core import nodes as node_words
        patches = [mock.patch.dict(os.environ, {node_words.LISTEN_ENV: "127.0.0.1:1"}),
                   mock.patch.object(self.web, "proxy_panel", return_value=self.fake_panel)]
        for each in patches:
            each.start()
            self.addCleanup(each.stop)

    def reads(self) -> set:
        """The files under the state directory one ``snapshot`` reads, every part built."""
        seen = self.reads_of(self.snap)
        data = self.last
        for tab in ("config", "repos", "nodes", "proxy"):
            self.assertIn(tab, data)
            self.assertNotIn("error", data[tab], tab)
        return seen

    def reads_of(self, call) -> set:
        """The files under the state directory ``call`` reads: Path.read_text and read_bytes (core/state.py read_json and
        read_object end in the first) and open() for reading; what it returned is ``last``."""
        import builtins
        seen, state = set(), str(self.state)

        def note(path):
            if isinstance(path, (str, os.PathLike)) and str(path).startswith(state + os.sep):
                seen.add(Path(path))
        read_text, read_bytes, opened = Path.read_text, Path.read_bytes, builtins.open

        def text(path, *args, **kwargs):
            note(path)
            return read_text(path, *args, **kwargs)

        def raw(path, *args, **kwargs):
            note(path)
            return read_bytes(path, *args, **kwargs)

        def open_(file, mode="r", *args, **kwargs):
            if not set(mode) & set("wax+"):
                note(file)
            return opened(file, mode, *args, **kwargs)
        with mock.patch.object(Path, "read_text", text), mock.patch.object(Path, "read_bytes", raw), \
                mock.patch.object(builtins, "open", open_):
            self.last = call()
        return seen

    def uncovered(self, read) -> list:
        """The files read that no source stands for: a source is the file itself or the directory it is in. The question and job
        records 托管与等待's list reads through their indexes in memory (core/store.py) are stood for by its stamp of them
        (``recent_stamp``, app/web/web_autonomy.py), not by a path."""
        sources = set(self.web.sources(self.web.context()))
        indexed = {self.state / "questions", records_dir(self.state)}
        return sorted(str(path.relative_to(self.state)) for path in read
                      if path not in sources and path.parent not in sources and path.parent not in indexed)

    def test_every_file_the_snapshot_reads_is_a_source_of_the_stamps(self):
        read = self.reads()
        names = {str(path.relative_to(self.state)) for path in read}
        # The fixture does read what each tab reads, or the gate would pass for nothing.
        for expected in ("main-thread.json", "workspace-config.json", "assist-state.json", "repos.json",
                         "nodes/registry.json", "nodes/box/link.json", "nodes/box/latest.json", "proxy/settings.json"):
            self.assertIn(expected, names)
        self.assertTrue(any(name.startswith("proxy/contacts/") for name in names), names)
        self.assertTrue(any(name.startswith("launch-") for name in names), names)
        self.assertEqual(self.uncovered(read), [])

    def test_each_part_reads_only_files_its_own_sources_stand_for(self):
        """T970: a push between full looks builds again only the parts whose sources moved, so each part's reads must be its own
        sources' (part_sources), not only some tab's."""
        self.snap()
        every = lambda: self.web.snapshot("dm", fresh=False)  # noqa: E731
        common = self.reads_of(every)  # Nothing built again: what every snapshot reads (the tabs, the 代答 panel).
        sources = self.web.part_sources(self.web.context())
        parts = sorted(self.web.built)
        self.assertEqual(set(parts), {"launch", "config", "repos", "nodes", "proxy", "workspace", "home", "about"})
        for part in parts:
            with self.subTest(part):
                self.web.built.pop(part)
                read = self.reads_of(every) - common
                self.assertIn(part, self.web.built)
                own = set(sources[part])
                self.assertEqual(sorted(str(path.relative_to(self.state)) for path in read
                                        if path not in own and path.parent not in own), [])

    def test_the_gate_names_a_file_a_source_leaves_out(self):
        read = self.reads()
        real = web_settings.WebSettings.tab_sources
        for tab, left in ((web_settings.NODES, "nodes/box/link.json"),
                          (web_settings.PROXY_TAB, "proxy/contacts"), (web_settings.CONFIG, "launch-models")):
            def without(self_, ctx, tab=tab, left=left):
                found = real(self_, ctx)
                found[tab] = [path for path in found[tab] if not str(path).endswith(left)]
                return found
            with mock.patch.object(web_settings.WebSettings, "tab_sources", without):
                missing = self.uncovered(read)
            self.assertTrue(missing and all(name.startswith(left) for name in missing), (left, missing))

    def test_a_change_of_a_tab_the_stamps_did_not_cover_moves_them(self):
        from covey.core import nodes, proxy as proxy_records
        state = self.state
        link = nodes.node_dir(state, "box") / "link.json"
        os.utime(link, ns=(60 * 10 ** 9 * 1000,) * 2)  # Coarse 1-min stamp: age before rewriting so the write crosses a minute.
        steps = {
            "设备 (a node's link)": lambda: nodes.write_link(state, "box", connected=False),
            "设备 (the registry)": lambda: write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": {"local": {}}}),
            "代答 (its settings)": lambda: write_json(proxy_records.proxy_dir(state) / "settings.json", {"enabled": False}),
            "代答 (a contact)": lambda: proxy_records.write_contact(state, {"key": "k2", "name": "乙", "kind": "p2p", "added_at": 2.0}),
            "开话题 (the last launch)": lambda: write_json(state / "launch-defaults.json", {"model": "x"}),
            "开话题 (a model menu)": lambda: write_json(state / "launch-models" / "claude.json", {"updated_at": 1, "models": {}}),
            "开话题 (the recent picks)": lambda: write_json(state / "model-usage.json", {"picks": []}),
        }
        for name, change in steps.items():
            before = self.web.stamps()
            change()
            self.assertNotEqual(self.web.stamps(), before, name)
        before = self.web.stamps()  # Only the mtime: a record a writer on the network disk left with the same size.
        os.utime(state / "proxy" / "contacts", ns=(1, 1))
        self.assertNotEqual(self.web.stamps(), before)

    def test_a_plugin_page_that_replaces_the_proxy_tab_leaves_its_data_in_the_item(self):
        """An enabled plugin whose settings page replaces 代答 (``proxy_redirect``) takes the tab's place on the page, but the chat
        area still reads ``proxy`` (each contact's targets and the replies held back, data contract v95): the part is built as long
        as this deployment has 代答, and a reply held back later builds it again."""
        from covey.core import proxy as proxy_records
        proxy_records.write_contact(self.state, {"key": "p2p:ou_demo", "name": "乙", "kind": "p2p", "target": "ou_demo",
                                                 "chat_id": "oc_demo", "added_at": 2.0})
        redirect = {"plugin_id": "demo-conn", "page_id": "proxy", "title": "代答"}
        with mock.patch.object(web_settings, "proxy_replacement_page", return_value=redirect):
            data = self.snap()
            self.assertEqual(data["proxy_redirect"], redirect)
            self.assertNotIn(web_settings.PROXY_TAB, [tab["key"] for tab in data["tabs"]])
            self.assertIn("proxy", data)
            self.assertTrue(data["proxy"]["enabled"])
            contact = next(c for c in data["proxy"]["contacts"] if c["key"] == "p2p:ou_demo")
            self.assertEqual((contact["target_chat_id"], contact["target_open_id"]), ("oc_demo", "ou_demo"))
            self.assertNotIn("held", contact)
            before = self.web.stamps()
            proxy_records.write_batch(self.state, {"id": "b1", "contact": "p2p:ou_demo", "status": "held", "reply": "先这样回",
                                                   "created_at": 3.0, "updated_at": 3.0})
            self.assertNotEqual(self.web.stamps(), before)
            data = self.web.snapshot("dm", fresh=False)
            contact = next(c for c in data["proxy"]["contacts"] if c["key"] == "p2p:ou_demo")
            self.assertEqual([held["id"] for held in contact["held"]], ["b1"])
            with mock.patch.object(self.web, "proxy_panel", return_value=None):  # No 代答 in this deployment: nothing to read.
                self.assertNotIn("proxy", self.snap())

    def test_what_changes_all_the_time_moves_the_stamps_once_a_minute(self):
        from covey.core import nodes
        for name in ("latest.json", "link.json"):
            target = nodes.node_dir(self.state, "box") / name
            os.utime(target, ns=(60 * 10 ** 9 * 1000, 60 * 10 ** 9 * 1000))
            before = self.web.stamps()
            os.utime(target, ns=(60 * 10 ** 9 * 1000 + 5 * 10 ** 9,) * 2)
            self.assertEqual(self.web.stamps(), before, name)
            os.utime(target, ns=(60 * 10 ** 9 * 1001,) * 2)
            self.assertNotEqual(self.web.stamps(), before, name)

    def test_every_file_of_the_home_the_home_block_reads_is_a_home_source(self):
        """v52: the home block reads the home's AGENTS.md, CLAUDE.md, .ignore, the mark and the skills; each is ``home_sources``
        (a skill's SKILL.md under ``.skills``: that folder stands for it; two levels down the full look's build sees it)."""
        from covey.core import home as homes
        work = Path(self.ctx.default_workdir)  # Holds .git (setUp): taken over, so its files are written here by hand.
        for name, text in (("AGENTS.md", homes.AGENTS_TEXT), ("CLAUDE.md", homes.AGENTS_TEXT), (".ignore", homes.IGNORE_TEXT),
                           (homes.SEED_MARK, "{}\n")):
            (work / name).write_text(text)
        (work / ".skills" / "writer").mkdir(parents=True, exist_ok=True)
        (work / ".skills" / "writer" / "SKILL.md").write_text("---\ndescription: 写报告\n---\n")
        import builtins
        seen = set()
        read_bytes, opened = Path.read_bytes, builtins.open

        def raw(path, *args, **kwargs):
            seen.add(Path(path))
            return read_bytes(path, *args, **kwargs)

        def open_(file, mode="r", *args, **kwargs):
            if isinstance(file, (str, os.PathLike)) and not set(mode) & set("wax+"):
                seen.add(Path(file))
            return opened(file, mode, *args, **kwargs)
        with mock.patch.object(Path, "read_bytes", raw), mock.patch.object(builtins, "open", open_):
            block = self.snap()["home"]
        self.assertEqual(block["skills"], [{"name": "writer", "desc": "写报告", "depth": 1}])
        mine = sorted(str(path.relative_to(work)) for path in seen if work in path.parents)
        self.assertLessEqual({"AGENTS.md", "CLAUDE.md", ".ignore"}, set(mine))
        sources = self.web.home_sources(work)
        uncovered = [name for name in mine if work / name not in sources
                     and not any(source in (work / name).parents for source in sources)]
        self.assertEqual(uncovered, [])
        self.assertIn(web_settings.homes.path(self.state), self.web.tab_sources(self.web.context())[web_settings.HOME])

    def test_the_homes_files_are_stamped_at_most_every_ten_seconds_and_a_slow_look_keeps_the_last(self):
        work = Path(self.ctx.default_workdir)
        ctx = self.web.context()
        first = self.web.home_stamps(ctx)
        (work / "AGENTS.md").write_text("# 新的\n")
        self.assertEqual(self.web.home_stamps(ctx), first)  # Within HOME_SECONDS: as it was.
        self.web.home_seen = (self.web.home_seen[0] - web_settings.HOME_SECONDS - 1, *self.web.home_seen[1:])
        moved = self.web.home_stamps(ctx)
        self.assertNotEqual(moved, first)
        import threading
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = web_settings.WebSettings.stamp

        def slow(path):
            if path.name == "AGENTS.md":
                gate.wait(10)
            return real(path)
        self.web.home_seen = (self.web.home_seen[0] - web_settings.HOME_SECONDS - 1, *self.web.home_seen[1:])
        (work / "AGENTS.md").write_text("# 又改了\n")
        with mock.patch.object(web_settings.WebSettings, "stamp", side_effect=slow):
            began = time.monotonic()
            self.assertEqual(self.web.home_stamps(ctx), moved)  # A stat that hangs: this round keeps the last stamps,
            self.assertLess(time.monotonic() - began, web_settings.HOME_STAT_SECONDS + 0.4)
            began = time.monotonic()
            self.assertEqual(self.web.home_stamps(ctx), moved)  # and the next one does not wait on it again.
            self.assertLess(time.monotonic() - began, 0.2)
            gate.set()
            for _ in range(300):
                if not self.web.home_looking:
                    break
                time.sleep(0.01)
        self.assertNotEqual(self.web.home_stamps(ctx), moved)  # It came back: the next round has what it read.
        before = self.web.home_stamps(ctx)
        self.web.home_moved()  # A write of the page's: built again at once.
        self.assertNotEqual(self.web.home_stamps(ctx), before)

    def test_a_path_that_is_not_there_is_zero_and_nothing_raises(self):
        for path in self.state.glob("nodes/*/latest.json"):
            path.unlink()
        shutil.rmtree(self.state / "proxy" / "contacts")
        stamps = self.web.stamps()
        self.assertIn(0, stamps)
        # And the worktrees' scan and a late part (T970), the home's own files (v52: stamped coarsely, ``home_stamps``),
        # the list of the cards that went on by themselves (``recent_stamp``: the indexes in memory), 托管's 此刻生效
        # (``autonomy_stamp``: read once a minute), and 辅助模型's structured health window (``assist_stamp``: once a minute).
        self.assertEqual(len(stamps), len(self.web.sources(self.web.context())) + 6)


class PartsTest(SettingsCase):
    """T970 (2026-11-29 on the live page: a 代答 model picked took 6 to 8 s to show, the push before its ack built every tab again,
    the worktrees' scan 1 to 4 s of it): between full looks a push builds again only the parts whose files moved; the worktrees, once
    scanned, are scanned again in a thread of their own; the push before a 设置 op's ack waits for the other thread's."""

    def counted(self, *names):
        found = {}
        for name in names:
            patch = mock.patch.object(self.web, name, wraps=getattr(self.web, name))
            found[name] = patch.start()
            self.addCleanup(patch.stop)
        return found

    def test_a_push_between_full_looks_builds_only_the_parts_whose_files_moved(self):
        first = self.web.snapshot("dm")
        calls = self.counted("config", "repos", "workspaces")
        built = lambda: {name: mock_.call_count for name, mock_ in calls.items()}  # noqa: E731
        self.assertEqual(self.web.snapshot("dm", fresh=False), first)  # Nothing moved: nothing built, the same item.
        self.assertEqual(built(), {"config": 0, "repos": 0, "workspaces": 0})
        settings.update(self.ctx.state_dir, compact_tokens=0)  # main-thread.json: 配置 and the old 工作区 page read it.
        again = self.web.snapshot("dm", fresh=False)
        self.assertEqual(built(), {"config": 1, "repos": 0, "workspaces": 1})
        self.assertNotEqual(again["config"], first["config"])
        self.assertIs(again["repos"], first["repos"])
        write_json(repomap.path(self.ctx.state_dir), {"schema": 1, "repos": {"extra": {"path": str(self.work)}}})  # repos.json: 仓库.
        self.web.snapshot("dm", fresh=False)
        self.assertEqual(built(), {"config": 1, "repos": 1, "workspaces": 2})
        self.web.snapshot("dm", fresh=False, background=True)
        self.web.snapshot("dm")  # A full look: every part.
        self.assertEqual(built(), {"config": 2, "repos": 2, "workspaces": 3})

    def test_a_part_that_cannot_be_read_is_built_again_next_time(self):
        self.web.snapshot("dm")
        with mock.patch.object(self.web, "repos", side_effect=OSError("stuck")):
            self.web.built.pop("repos")
            self.assertIn("error", self.web.snapshot("dm", fresh=False)["repos"])
        self.assertNotIn("repos", self.web.built)
        self.assertNotIn("error", self.web.snapshot("dm", fresh=False)["repos"])

    def test_a_part_that_hangs_is_shown_as_last_built_and_pushed_when_it_comes_back(self):
        """2026-11-29 on the live page 设备's part read for 560 s and 217 s on the network disk, holding the whole build and the settings'
        lock: now it holds only its own part, shown as last built, built once at a time, and what it read is pushed when it comes back."""
        import threading
        first = self.web.snapshot("dm")
        gate, calls = threading.Event(), []

        def slow(*args, **kwargs):
            calls.append(1)
            gate.wait(10)
            return {"summary": "后来的", "items": []}
        with mock.patch.object(self.web, "repos", side_effect=slow):
            began = time.monotonic()
            again = self.web.snapshot("dm", wait=0.2)  # A full look: every part.
            self.assertLess(time.monotonic() - began, 3)
            self.assertEqual((again["repos"], again["config"]), (first["repos"], first["config"]))  # As last built.
            before = self.web.stamps()
            self.web.snapshot("dm", wait=0.2)
            self.assertEqual(len(calls), 1)  # Still reading: not built again.
            gate.set()
            for _ in range(300):
                if "repos" not in self.web.running:
                    break
                time.sleep(0.01)
            self.assertNotEqual(self.web.stamps(), before)  # Came back: the next push has it.
            self.assertEqual(self.web.snapshot("dm", fresh=False)["repos"]["summary"], "后来的")
            self.assertEqual(len(calls), 1)

    def test_a_part_never_built_that_hangs_says_so(self):
        import threading
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(self.web, "repos", side_effect=lambda *args, **kwargs: gate.wait(10) and {}):
            data = self.web.snapshot("dm", wait=0.2)
        self.assertEqual(data["repos"], {"error": web_settings.SLOW_PART})
        self.assertNotIn("error", data["config"])
        gate.set()

    def test_the_worktrees_are_scanned_again_in_their_own_thread_and_a_new_scan_moves_the_stamps(self):
        scans = []

        def page(state_dir, now):
            scans.append(now)
            return {"total": len(scans), "prunable": []}

        def total(**kwargs):
            return self.web.snapshot("dm", time.time(), **kwargs)["repos"]["worktrees"]["total"]
        with mock.patch.object(web_settings, "worktrees_page", side_effect=page), mock.patch.object(web_settings, "WORKTREE_CACHE", 0.3):
            self.assertEqual(total(background=True), 1)  # The first: in the build.
            before = self.web.stamps()
            time.sleep(0.35)
            self.assertEqual(total(background=True), 1)  # Older: as it was, at once, and scanned again in a thread.
            for _ in range(200):
                if not self.web.scanning:
                    break
                time.sleep(0.01)
            self.assertEqual(len(scans), 2)
            self.assertNotEqual(self.web.stamps(), before)  # Found something new: the next push has it.
            self.assertEqual(total(fresh=False, background=True), 2)
            self.assertEqual(len(scans), 2)
            time.sleep(0.35)
            # Without ``background`` (a caller that wants it now) an older scan is done again in the build, as before.
            self.assertEqual(total(), 3)

    def test_the_home_block_is_built_in_the_background_at_the_start_and_a_settings_ack_never_waits_on_it(self):
        """v52: the home is on the network disk. Built once as the Bridge starts (``warm``), so the push before another setting's
        ack (T1001: 0.3 s) shows it as last built and does not wait PART_SECONDS for a part never built."""
        import threading
        self.assertTrue(self.web.warm())
        self.assertIn(web_settings.HOME, self.web.built)
        calls = self.counted("home")
        self.web.snapshot("dm", fresh=False)
        self.assertEqual(calls["home"].call_count, 0)  # Warmed with the key a push builds it by: not built again.
        gate = threading.Event()
        self.addCleanup(gate.set)
        with mock.patch.object(self.web, "home", side_effect=lambda ctx: gate.wait(10) and {}):
            began = time.monotonic()
            data = self.web.snapshot("dm", wait=3.0, need=web_settings.parts_of({"what": "row"}))
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertIn("path", data["home"])  # As last built.
            gate.set()
        self.assertEqual(web_settings.parts_of({"what": "home_file_save"}), frozenset({web_settings.HOME}))
        self.assertEqual(web_settings.parts_of({"what": "repo_rules_peek"}), frozenset())
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
            with mock.patch.object(sync.ops.web_settings, "warm") as warm:
                sync.threads()
                sync.threads()
            for _ in range(100):
                if warm.call_count:
                    break
                time.sleep(0.01)
        self.assertEqual(warm.call_count, 1)  # Once a process.

    def test_the_push_before_a_settings_ack_waits_for_the_other_threads_push(self):
        import threading
        with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")}):
            sync = WebSync(self.app.runtime, self.env)
        sync.client.request = mock.Mock(return_value={})
        self.assertTrue(sync.settings_lock.acquire(blocking=False))
        threading.Timer(0.2, sync.settings_lock.release).start()
        self.assertEqual(sync.push_settings("dm", time.time(), wait=5.0), 1)
        self.assertEqual(sync.client.request.call_args.args[:2], ("POST", "/sync/upsert"))
        self.assertTrue(sync.settings_lock.acquire(blocking=False))
        try:
            self.assertEqual(sync.push_settings("dm", time.time()), 0)  # The pass thread's own turn does not wait.
        finally:
            sync.settings_lock.release()
        with mock.patch.object(sync, "push_settings", return_value=0) as push, \
                mock.patch.object(self.app.runtime.access, "owner_chat", return_value="dm"):
            sync.before_ack("settings")
            sync.settings_due = False
            sync.before_ack("launch")
        # A launch pushes nothing before its ack (T1083): what the next one preselects is the pass's, due now.
        self.assertEqual([call.kwargs.get("wait") for call in push.call_args_list], [web_sync_app.SETTINGS_LOCK_WAIT])
        self.assertTrue(sync.settings_due)


class LockHeldTest(SettingsCase):
    """T907 W2-D 包 E (P2-2): a push that finds its lock held leaves a mark and logs at most once a minute; the item's next turn pushes
    in full."""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.ctx.state_dir / "web.json")})
        p.start()
        self.addCleanup(p.stop)
        self.sync = WebSync(self.app.runtime, self.env)
        log = mock.patch.object(self.app.runtime, "log")
        self.log = log.start()
        self.addCleanup(log.stop)
        self.sync.client.request = mock.Mock(return_value={})
        # name -> (the lock, how to call its push), each with what makes the push go as far as its ``catch_up``.
        self.upgrader = SimpleNamespace(on=lambda: True, stamps=lambda: (1,), view=lambda: {"v": 1})
        self.tidy = SimpleNamespace(web_stamps=lambda: (1,), web_view=lambda now: None)
        for each in (mock.patch.object(self.sync.ops, "_upgrader", self.upgrader),
                     mock.patch.object(self.env, "tidy", self.tidy, create=True)):
            each.start()
            self.addCleanup(each.stop)
        self.pushes = {"settings": (self.sync.settings_lock, lambda: self.sync.push_settings("dm", 0.0)),
                       "tidy": (self.sync.tidy_lock, lambda: self.sync.push_tidy(0.0)),
                       "memory": (self.sync.memory_lock, lambda: self.sync.push_memory()),
                       "memory center": (self.sync.center_lock, lambda: self.sync.push_memory_center()),
                       "upgrade": (self.sync.upgrade_lock, lambda: self.sync.push_upgrade()),
                       "quota": (self.sync.quota_lock, lambda: self.sync.push_quota()),
                       "home files": (self.sync.home_files_lock, lambda: self.sync.push_home_files())}

    def lines(self):
        return [call.args[0] for call in self.log.call_args_list if "its lock is held" in call.args[0]]

    def test_a_lock_that_is_held_leaves_a_mark_and_one_line_a_minute(self):
        for name, (lock, push) in self.pushes.items():
            with self.subTest(name):
                self.log.reset_mock()
                self.assertTrue(lock.acquire(blocking=False))
                try:
                    self.assertEqual(push(), 0)
                    self.assertIn(name, self.sync.held)
                    first = self.sync.held[name]
                    self.assertEqual(push(), 0)  # Within the minute: no second line, and the mark keeps its first time.
                    self.assertEqual(self.sync.held[name], first)
                    lines = self.lines()
                    self.assertEqual(len(lines), 1)
                    self.assertTrue(lines[0].startswith(f"web sync {name} skipped: its lock is held (since "), lines)
                    self.sync.held_logged[name] -= web_sync_app.HELD_LOG_SECONDS + 1  # A minute on.
                    push()
                    self.assertEqual(len(self.lines()), 2)
                finally:
                    lock.release()

    def test_the_next_turn_pushes_in_full_and_clears_the_mark(self):
        seen = []
        real = self.sync.catch_up
        self.sync.catch_up = lambda name, full: seen.append((name, real(name, full))) or seen[-1][1]
        for name, (lock, push) in self.pushes.items():
            with self.subTest(name):
                seen.clear()
                push()
                self.assertEqual(seen, [(name, False)])  # Not held before: not full.
                self.assertTrue(lock.acquire(blocking=False))
                try:
                    push()
                finally:
                    lock.release()
                self.assertIn(name, self.sync.held)
                seen.clear()
                push()
                self.assertEqual(seen, [(name, True)])
                self.assertNotIn(name, self.sync.held)
                seen.clear()
                push()
                self.assertEqual(seen, [(name, False)])  # Once.

    def test_the_settings_item_is_built_in_full_the_turn_after_and_is_due(self):
        self.sync.settings_items("dm", 0.0, False)  # Built: nothing left due.
        self.assertFalse(self.sync.settings_due)
        self.assertTrue(self.sync.settings_lock.acquire(blocking=False))
        try:
            self.sync.push_settings("dm", 1.0)
        finally:
            self.sync.settings_lock.release()
        self.assertTrue(self.sync.settings_due)
        with mock.patch.object(self.sync, "settings_items", wraps=self.sync.settings_items) as items:
            self.sync.push_settings("dm", 2.0)
        self.assertEqual(items.call_args.args[2], True)  # ``full``

    def test_a_forced_memory_center_push_does_not_mark_and_still_waits(self):
        lock = self.sync.center_lock
        self.assertTrue(lock.acquire(blocking=False))
        try:
            with mock.patch.object(web_sync_app, "CENTER_LOCK_WAIT", 0.01):
                self.assertEqual(self.sync.push_memory_center(force=True), 0)
        finally:
            lock.release()
        self.assertNotIn("memory center", self.sync.held)
        self.assertEqual(self.lines(), [])

class SwitchToDeviceTest(unittest.TestCase):
    """用户 D2Y4T: an older page's 换配置 that names a workspace on a device moves only a topic already on a device there; a
    topic of this machine is refused (app/web/web_switch.py TO_DEVICE)."""

    def place(self, current_device):
        from covey.app.web import web_switch
        from covey.core import devices
        binding = devices.Binding(Path("/standin"), "gpu1", "/home/me/proj", "gpu1:/home/me/proj")
        env = SimpleNamespace(runtime=SimpleNamespace(access=SimpleNamespace(allows_device=lambda chat, alias: True)))
        ctx = SimpleNamespace(state_dir=Path("/state"), default_workdir=Path("/home"))
        current = {"workspace": "home", "run_mode": "direct", "device": current_device}
        with mock.patch("covey.app.web.web_launch.workspace_config",
                        return_value=({"workspaces": {"gpu1-proj": binding.value}}, {}, {})), \
                mock.patch("covey.core.workspaces.resolve_binding", return_value=("gpu1-proj", binding)), \
                mock.patch.object(devices, "undeclared_refusal", return_value=""):
            return web_switch._place(env, ctx, "chat", current, "gpu1-proj", "direct", "claude", {"title": "Claude Code"})

    def test_a_topic_here_is_never_moved_onto_a_device(self):
        from covey.app.web import web_switch
        with self.assertRaisesRegex(ValueError, "执行设备入口已下线"):
            self.place("")
        self.assertIn("covey device", web_switch.TO_DEVICE)

    def test_a_topic_already_on_a_device_may_still_switch_to_a_workspace_there(self):
        self.assertEqual(self.place("gpu1"), {"workspace": "gpu1-proj", "workdir": "gpu1:/home/me/proj", "run_mode": "direct",
                                              "branch": ""})


class PrefsMigrationTest(unittest.TestCase):
    """core/migrate.py prefs_v1: one-time migration of personal preference env vars into web settings JSON."""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_migrates_custom_values_and_empty_digest_as_off_without_overwriting_existing_keys(self):
        from covey.core import butler_settings, migrate, proxy as proxy_records
        env = {
            "LARK_BRIDGE_DIGEST_TIMES": "09:30,23:30",
            "LARK_BRIDGE_QUIET_HOURS": "23:30-08:30",
            "LARK_BRIDGE_AUTO_UPGRADE": "05:00",
            "LARK_BRIDGE_PROXY_REPLY_CHECK": "hold",
        }
        written, failed = migrate.prefs_v1(self.state, environ=env)
        self.assertEqual((written, failed), (4, []))
        loaded = butler_settings.load(self.state)
        self.assertEqual((loaded.digest_times, loaded.quiet_hours, loaded.auto_upgrade),
                         ("09:30,23:30", "23:30-08:30", "05:00"))
        self.assertEqual(proxy_records.read_settings(self.state)["reply_check"], "hold")
        # Already written: a second run with different env values does not overwrite web settings.
        written2, failed2 = migrate.prefs_v1(self.state, environ={"COVEY_DIGEST_TIMES": "off", "COVEY_PROXY_REPLY_CHECK": "off"})
        self.assertEqual((written2, failed2), (0, []))
        self.assertEqual(butler_settings.load(self.state).digest_times, "09:30,23:30")
        self.assertEqual(proxy_records.read_settings(self.state)["reply_check"], "hold")

    def test_empty_digest_keeps_default_off_migrates_and_offline_migrate_leaves_prefs_pending(self):
        from covey.core import butler_settings, migrate, proxy as proxy_records
        # Offline maintenance (no workdir) must never mark prefs_v1 done before Bridge startup brings the manifest env.
        migrate.migrate(self.state)
        self.assertNotIn(migrate.PREFS_V1, migrate.done(self.state))
        # Empty COVEY_DIGEST_TIMES had default semantics (09:30,21:30); explicit "off" disables it.
        written, failed = migrate.prefs_v1(self.state, environ={"COVEY_DIGEST_TIMES": ""})
        self.assertEqual((written, failed), (0, []))
        self.assertFalse(butler_settings.path(self.state).exists())
        written, failed = migrate.prefs_v1(self.state, environ={"COVEY_DIGEST_TIMES": "off"})
        self.assertEqual((written, failed), (1, []))
        self.assertEqual(butler_settings.load(self.state).digest_times, "off")
        # Unreadable proxy/settings.json fails safely instead of overwriting existing proxy settings.
        proxy_path = proxy_records.proxy_dir(self.state) / "settings.json"
        proxy_path.parent.mkdir(parents=True, exist_ok=True)
        proxy_path.write_text("{corrupt")
        written, failed = migrate.prefs_v1(self.state, environ={"COVEY_PROXY_REPLY_CHECK": "hold"})
        self.assertEqual((written, failed), (0, ["proxy/settings.json"]))
        self.assertEqual(proxy_path.read_text(), "{corrupt")


class GoneModelTest(unittest.TestCase):
    """A saved model no route takes now (its provider retired, its gateway's plugin gone) is said so on 配置: each section's
    供应商 and 模型 rows and the title bar, never the Harness's own provider or the bare id as if it ran, and choosing the
    Harness's own provider (or a new topic's default) gets away from it; the 受限自动备用 chain shows it so and a save of
    a chain naming one is refused as such, though a catalog not yet pruned still lists it."""

    # As app/launch_models.py ``_menu`` writes them: Claude Code's own models under its own provider, anthropic.
    OWN = {'harness': 'claude', 'title': 'Claude Code', 'provider': 'anthropic', 'provider_title': 'Claude 自带',
           'display_name': 'Opus 5.5', 'levels': ['high'], 'recommended': 'high', 'bridge_tools': True, 'ask_once': True}
    ACME = {**OWN, 'provider': 'acme', 'provider_title': 'Acme', 'display_name': 'Acme Opus 5'}

    def setUp(self):
        import tempfile
        from covey.core import acp_agents
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        patches = (mock.patch.object(gateways, 'all_gateways', return_value=()),
                   mock.patch.object(gateways, 'dsh_gateway', return_value=None),
                   mock.patch.object(plugin_gateways, 'turn_relays', return_value=()),
                   mock.patch.object(acp_agents, 'for_model', side_effect=lambda model, paths=None: (None, model)))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_every_section_says_a_saved_model_is_gone_and_why(self):
        from covey.cards import settings_rows
        choices = {'claude:opus': self.OWN}
        saved = settings.Settings(
            harness='claude', model='gonegw/claude-opus-5',
            topic_defaults=settings.TopicDefaults(harness='claude', model='traex/claude-opus-5-5'),
            assist=settings.AssistChoice(harness='claude', model='gonegw/claude-opus-5'),
            fallback=settings.FallbackChoice('claude', 'doubao/claude-opus-5-5', ''))
        sections = {
            'model': settings_rows.butler_setting_list(saved, choices, 20, (), self.state),
            't_model': settings_rows.topic_settings(saved.topic_defaults, choices, (), 20, state_dir=self.state),
            'a_model': settings_rows.assist_setting_list(saved, choices, 20, {'options': [], 'current': 'claude'}, self.state),
            'b_model': settings_rows.backup_setting_list(saved, choices, 20, self.state)}
        missing = ('它的模型网关没装、没配或已停用', '这个模型现在发不出去：到「设置 → 插件」装上或启用它，或换一个模型')
        expected = {'model': ('gonegw/claude-opus-5', 'missing:gonegw', 'gonegw', *missing),
                    't_model': ('traex/claude-opus-5-5', 'retired:traex', 'TRAE', '供应商「TRAE」已下线', '这个模型不能再用了'),
                    'a_model': ('gonegw/claude-opus-5', 'missing:gonegw', 'gonegw', *missing),
                    'b_model': ('doubao/claude-opus-5-5', 'retired:doubao', '豆包', '供应商「豆包」已下线', '这个模型不能再用了')}
        for key, rows in sections.items():
            with self.subTest(section=key):
                model, gone_key, name, reason, notice = expected[key]
                found = next(web_settings.row(row) for row in rows if row.key == key)
                self.assertEqual(found['current'], model)
                self.assertEqual(found['text'], f'{model}（已失效：{reason}）')
                self.assertIn(notice, found['notice'])
                # The 供应商 row says it is gone too: never the Harness's own provider (Claude 自带) as if it ran there,
                # which stays offered to get away from it.
                provider = next(web_settings.row(row) for row in rows if row.key == key.replace('model', 'provider'))
                self.assertEqual((provider['current'], provider['text']), (gone_key, f'{name}（已失效）'))
                self.assertIn({'value': 'anthropic', 'text': 'Claude 自带'}, provider['options'])
        title = settings_rows.config_subtitle(saved, choices, True, state_dir=self.state)
        self.assertIn('traex/claude-opus-5-5（已失效）', title)
        self.assertIn('gonegw/claude-opus-5（已失效）', title)
        # A menu drawn before the catalog was pruned still lists it: the title bar says it is gone all the same.
        unpruned = {**choices, 'claude:gonegw/claude-opus-5': {**self.OWN, 'display_name': 'Gone Opus 5'}}
        self.assertIn('Gone Opus 5（已失效）', settings_rows.config_subtitle(saved, unpruned, True, state_dir=self.state))
        # Its entry there is under the Harness's own provider: the 供应商 row says it is gone all the same.
        rows = {row.key: web_settings.row(row) for row in settings_rows.butler_setting_list(saved, unpruned, 20, (), self.state)}
        self.assertEqual((rows['provider']['current'], rows['provider']['text']), ('missing:gonegw', 'gonegw（已失效）'))
        self.assertEqual(rows['model']['text'], 'Gone Opus 5（已失效：它的模型网关没装、没配或已停用）')
        # A model the menu has, or one with no route problem, is drawn as before: no mark, no notice.
        fine = settings.Settings(harness='claude', model='opus')
        rows = {row.key: web_settings.row(row) for row in settings_rows.butler_setting_list(fine, choices, 20, (), self.state)}
        self.assertEqual((rows['model']['text'], 'notice' in rows['model']), ('Opus 5.5', False))
        self.assertEqual((rows['provider']['current'], rows['provider']['text']), ('anthropic', 'Claude 自带'))

    def test_with_only_another_gateway_left_the_provider_row_lists_no_bare_own_provider(self):
        from covey.cards import settings_rows
        saved = settings.Settings(harness='claude', model='gonegw/claude-opus-5')
        rows = settings_rows.butler_setting_list(saved, {'claude:acme/claude-opus-5': self.ACME}, 20, (), self.state)
        provider = next(web_settings.row(row) for row in rows if row.key == 'provider')
        self.assertEqual(provider['options'], [{'value': 'acme', 'text': 'Acme'},
                                               {'value': 'missing:gonegw', 'text': 'gonegw（已失效）'}])

    def test_choosing_the_own_provider_or_the_default_gets_away_from_a_gone_model(self):
        choices = {'claude:opus': self.OWN, 'claude:acme/claude-opus-5': self.ACME}

        def rows(model, empty):
            return web_rules.Rows('claude', model, 'high', empty, lambda: None, lambda entry, option: option,
                                  lambda **fields: fields)
        # 管家, 辅助模型, 备用 (no empty choice): Claude 自带 takes its first model, the budget where it offers it.
        self.assertEqual(web_rules.pick_provider(rows('gonegw/claude-opus-5', False), choices, 'anthropic', self.state),
                         {'model': 'opus', 'effort': 'high'})
        # 新话题默认: its 默认 leaves the model to the default.
        self.assertEqual(web_rules.pick_provider(rows('traex/claude-opus-5-5', True), choices, '', self.state),
                         {'model': '', 'effort': ''})
        # A model that runs: its own provider again is no change.
        self.assertEqual(web_rules.pick_provider(rows('opus', False), choices, 'anthropic', self.state), {})

    def test_an_acp_agent_gone_is_no_empty_provider_and_the_live_one_takes_over(self):
        from covey.cards import settings_rows
        agent = {'harness': 'acp', 'title': 'ACP', 'provider': 'acme', 'provider_title': 'Acme', 'display_name': 'Acme X',
                 'levels': [], 'bridge_tools': True, 'ask_once': True}
        choices = {'acp:acme/x': agent}
        defaults = settings.TopicDefaults(harness='acp', model='goneagent/x')
        rows = {row.key: web_settings.row(row)
                for row in settings_rows.topic_settings(defaults, choices, (), 20, state_dir=self.state)}
        self.assertEqual(rows['t_provider']['current'], 'missing:goneagent')
        self.assertNotIn('', [option['value'] for option in rows['t_provider']['options']])
        self.assertTrue(all(option['text'] for option in rows['t_provider']['options']), rows['t_provider']['options'])
        picked = web_rules.pick_provider(
            web_rules.Rows('acp', 'goneagent/x', '', True, lambda: None, lambda entry, option: option,
                           lambda **fields: fields), choices, 'acme', self.state)
        self.assertEqual(picked['model'], 'acme/x')

    def test_dsh_with_no_gateway_of_its_own_is_gone_whatever_its_model(self):
        from covey.cards import settings_rows
        defaults = settings.TopicDefaults(harness='dsh', model='')
        rows = {row.key: web_settings.row(row) for row in settings_rows.topic_settings(defaults, {}, (), 20, state_dir=self.state)}
        self.assertEqual(rows['t_model']['text'], '默认（已失效：它的模型网关没装、没配或已停用）')
        self.assertIn('notice', rows['t_model'])
        title = settings_rows.config_subtitle(settings.Settings(topic_defaults=defaults), {}, False, state_dir=self.state)
        self.assertEqual(title, '新话题 dsh（已失效）')

    def test_the_backup_chain_shows_a_gone_model_and_a_save_naming_one_is_refused_as_such(self):
        ws = web_settings.WebSettings(SimpleNamespace(settings=None))
        ctx = SimpleNamespace(state_dir=self.state)
        saved = settings.Settings(worker_failover=settings.WorkerFailover(enabled=True, chain=(
            settings.WorkerRoute(harness='claude', model='gonegw/claude-opus-5', effort='high'),)))
        item = ws.worker_failover(ctx, saved, {})['chain'][0]
        self.assertIn('（已失效：它的模型网关没装、没配或已停用）', item['label'])
        self.assertIn('这个模型现在发不出去', item['notice'])
        self.assertEqual(item['provider'], '')
        # The catalog still lists it (not pruned yet): the save is refused for what it is, not as a model off the menu.
        listed = {'claude:opus': self.OWN, 'claude:gonegw/claude-opus-5': self.OWN}
        with mock.patch.object(ws, 'apps', return_value={'claude': object()}), \
                mock.patch.object(ws, 'choices', return_value=listed):
            with self.assertRaisesRegex(ValueError, '第 1 顺位的备用模型 gonegw/claude-opus-5 已失效：它的模型网关没装'):
                ws.check_worker_chain(ctx, (settings.WorkerRoute('claude', 'gonegw/claude-opus-5', 'high'),))
            rule = settings.WorkerRule(source=settings.WorkerRoute('claude', ''),
                                       target=settings.WorkerRoute('claude', 'traex/claude-opus-5-5', ''))
            with self.assertRaisesRegex(ValueError, '第 1 条规则的备用模型 traex/claude-opus-5-5 已失效：供应商「TRAE」已下线'):
                ws.check_worker_rules(ctx, (rule,))
            self.assertEqual(ws.check_worker_chain(ctx, (settings.WorkerRoute('claude', 'opus', 'high'),))[0].model,
                             'opus')
