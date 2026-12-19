"""Web question card native visual samples and compact decision pack tests (data contract v111)."""
from __future__ import annotations

import json
import os
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.questions import question_samples
from covey.app.project import project_tools
from covey.app.web import web_collect, web_images, web_pairing
from covey.cards import question_cards
from covey.core import (checkpoint_write, decision_pack, device_transport as dt, maintenance_rules, ui_samples)
from covey.core.state import DAY


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def _make_png(path: Path, size: tuple[int, int] = (320, 200), color: tuple[int, int, int] = (24, 110, 230)) -> bytes:
    w, h = size
    row = b"\x00" + bytes(color) * w
    raw = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(row * h))
        + _png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


class DecisionPackTest(unittest.TestCase):
    def test_valid_plan_url_allows_strict_https_domains_only(self):
        good = "https://docs.example.com/docx/Abc123_plan?tab=1"
        self.assertEqual(decision_pack.valid_plan_url(good), good)
        for bad in (
            "",
            "http://docs.example.com/plan",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "https://localhost/plan",
            "https://127.0.0.1/plan",
            "https://[::1]/plan",
            "https://user:pass@example.com/plan",
            "https://docs.example.com:8443/plan",
            "https://docs.example.com/with space",
            "https://docs.example.com/\"quote\"",
            "https://docs.example.com/" + "a" * 520,
        ):
            with self.subTest(url=bad):
                self.assertEqual(decision_pack.valid_plan_url(bad), "")

    def test_only_decision_and_owner_asked_emit_decision_pack(self):
        base = {
            "id": "q1",
            "question": "采用哪一版交互方案？",
            "background": "当前需要回跳飞书看图",
            "evidence": "近 7 天共 105 题、等待 P90 达 38 分钟",
            "cost": "不选方案 A 对比需反复翻屏",
            "plan_url": "https://docs.example.com/docx/plan123",
            "plan_title": "样张与决策包方案",
            "options": [
                {"label": "方案 A（推荐）", "description": "并排网格，不选对比要反复翻屏"},
                {"label": "方案 B", "description": "分栏大图"},
            ],
        }
        for allowed in ("decision", "owner_asked"):
            with self.subTest(kind=allowed):
                pack = decision_pack.extract({**base, "kind": allowed})
                self.assertIsNotNone(pack)
                self.assertEqual(pack["background"], "当前需要回跳飞书看图")
                self.assertEqual(pack["evidence"], "近 7 天共 105 题、等待 P90 达 38 分钟")
                self.assertEqual(pack["cost"], "不选方案 A 对比需反复翻屏")
                self.assertEqual(pack["plan_url"], "https://docs.example.com/docx/plan123")
                self.assertEqual(pack["plan_title"], "样张与决策包方案")

        # Tier-1 confirmation cards, approval metadata, and simple follow-ups NEVER emit a decision pack.
        for blocked in ("deploy", "delete", "spend", "send", "occupy", "other", "blocked"):
            with self.subTest(kind=blocked):
                self.assertIsNone(decision_pack.extract({**base, "kind": blocked}))
        self.assertIsNone(decision_pack.extract({**base, "kind": "decision", "deploy": {"commits": ["abc"], "target": "prod"}}))
        self.assertIsNone(decision_pack.extract({**base, "kind": "decision", "approval": {"target": "prod"}}))

    def test_extracts_embedded_url_and_omits_missing_fields(self):
        q = {
            "id": "q1",
            "kind": "decision",
            "question": "选哪条路线？",
            "context": "详见方案：https://docs.example.com/docx/PlanXYZ （内含对比图）",
            "options": [
                {"label": "方案 A（推荐）", "description": "不选会导致后续返工成本翻倍"},
                {"label": "方案 B", "description": "旧做法"},
            ],
        }
        pack = decision_pack.extract(q)
        self.assertIsNotNone(pack)
        self.assertEqual(pack["plan_url"], "https://docs.example.com/docx/PlanXYZ")
        self.assertNotIn("https://docs.example.com", pack["background"])
        self.assertNotIn("evidence", pack)
        self.assertIn("返工", pack["cost"])

    def test_checkpoint_write_and_project_ask_validate_fields(self):
        bad_url_q = {
            "id": "q1",
            "kind": "decision",
            "question": "选哪一版？",
            "plan_url": "javascript:alert(1)",
            "options": [{"label": "A（推荐）", "description": "不选会慢"}, {"label": "B"}],
        }
        self.assertIn("plan_url", checkpoint_write.question_error(bad_url_q, 1))
        self.assertIn("plan_url", checkpoint_write.question_error(bad_url_q, 1, strict=True))

        bad_sample_q = {
            "id": "q1",
            "kind": "decision",
            "question": "选哪一版？",
            "options": [{"label": "A（推荐）", "description": "不选会慢", "sample": {"path": ""}}, {"label": "B"}],
        }
        self.assertIn("sample", checkpoint_write.question_error(bad_sample_q, 1))
        self.assertIn("sample", checkpoint_write.question_error(bad_sample_q, 1, strict=True))

        good_q = {
            "id": "q1",
            "kind": "decision",
            "question": "选哪一版？",
            "evidence": "实测快 40%",
            "cost": "不选需跳回飞书",
            "plan_url": "https://docs.example.com/docx/good1",
            "plan_title": "详细方案",
            "options": [
                {"label": "A（推荐）", "description": "不选需跳回飞书", "sample": {"path": "/tmp/a.png", "caption": "网格预览"}},
                {"label": "B", "description": "分栏预览", "sample": "/tmp/b.png"},
            ],
        }
        self.assertEqual(checkpoint_write.question_error(good_q, 1, strict=True), "")
        shaped = project_tools.ask_question(good_q, 1)
        self.assertEqual(shaped["evidence"], "实测快 40%")
        self.assertEqual(shaped["plan_url"], "https://docs.example.com/docx/good1")
        self.assertEqual(shaped["options"][0]["sample"], {"path": "/tmp/a.png", "caption": "网格预览"})
        self.assertEqual(shaped["options"][1]["sample"], "/tmp/b.png")


class QuestionSamplesSecurityAndStagingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def test_stage_local_image_caches_safely_without_leaking_path(self):
        src = self.root / "samples" / "variant a (1).png"
        _make_png(src, size=(400, 240))
        staged = question_samples.stage_local_image(self.state, "topic-abc", str(src), caption="方案 A 网格")
        self.assertEqual(staged["kind"], "image")
        self.assertEqual(staged["source"], "local")
        self.assertEqual(staged["w"], 400)
        self.assertEqual(staged["h"], 240)
        self.assertEqual(staged["caption"], "方案 A 网格")
        self.assertNotIn(str(self.root), json.dumps(staged, ensure_ascii=False))
        cached = question_samples.resolve_cached(self.state, staged["cache"])
        self.assertIsNotNone(cached)
        self.assertTrue(cached.is_file())
        self.assertTrue(cached.is_relative_to(question_samples.cache_root(self.state).resolve()))

    def test_security_rejects_symlinks_svg_fake_png_traversal_and_credentials(self):
        real_img = self.root / "real.png"
        _make_png(real_img)
        link = self.root / "link.png"
        os.symlink(real_img, link)
        res_link = question_samples.stage_local_image(self.state, "t1", str(link))
        self.assertEqual(res_link["note"], ui_samples.DENIED)
        self.assertNotIn("cache", res_link)

        svg = self.root / "evil.svg"
        svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
        res_svg = question_samples.stage_local_image(self.state, "t1", str(svg))
        self.assertEqual(res_svg["note"], ui_samples.NOT_IMAGE)

        fake_png = self.root / "fake.png"
        fake_png.write_text("<html><script>alert(1)</script></html>")
        res_fake = question_samples.stage_local_image(self.state, "t1", str(fake_png))
        self.assertEqual(res_fake["note"], ui_samples.NOT_IMAGE)

        secret_img = self.root / ".ssh" / "id_rsa.png"
        _make_png(secret_img)
        res_secret = question_samples.stage_local_image(self.state, "t1", str(secret_img))
        self.assertEqual(res_secret["note"], ui_samples.DENIED)

        rel_res = question_samples.stage_local_image(self.state, "t1", "relative.png")
        self.assertEqual(rel_res["note"], ui_samples.NOT_ABSOLUTE)

        # resolve_cached strictly blocks path traversal and symlinks inside cache.
        self.assertIsNone(question_samples.resolve_cached(self.state, "../real.png"))
        self.assertIsNone(question_samples.resolve_cached(self.state, "t1/../../etc/passwd"))
        self.assertIsNone(question_samples.resolve_cached(self.state, "/etc/passwd"))

    def test_remote_device_image_and_card_sync_and_offline_fallback(self):
        img_bytes = _make_png(self.root / "remote_src.png", size=(300, 180))
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-dev", device="mac-dev", remote_workdir="/work")
        fake_link = mock.Mock()
        fake_link.get_file.return_value = img_bytes

        with mock.patch.object(question_samples.device_files, "look", return_value=[{
            "exists": True, "is_file": True, "denied": False, "realpath": "/work/out/shot.png", "size": len(img_bytes),
        }]), mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link):
            carried = question_samples.carry_for_turn(ctx, [{
                "id": "q1",
                "kind": "decision",
                "question": "选哪一版？",
                "options": [
                    {"label": "方案 A（推荐）", "sample": {"path": "/work/out/shot.png", "caption": "远程样张"}},
                    {"label": "方案 B"},
                ],
            }])
        sample = carried[0]["options"][0]["sample"]
        self.assertEqual(sample["kind"], "image")
        self.assertEqual(sample["source"], "device")
        self.assertEqual(sample["w"], 300)
        self.assertNotIn("/work/out/shot.png", json.dumps(sample, ensure_ascii=False))
        self.assertIsNotNone(question_samples.resolve_cached(self.state, sample["cache"]))

        # Offline device never raises or blocks card creation.
        with mock.patch.object(question_samples.device_files, "look", side_effect=dt.DeviceError("offline")):
            offline = question_samples.stage_remote_image(ctx, "/work/out/shot.png", caption="离线")
        self.assertEqual(offline["note"], ui_samples.DEVICE_UNAVAILABLE)
        self.assertEqual(offline["source"], "device")

        # Remote CardKit JSON pulls and makes inert cleanly.
        card_json = json.dumps([{"tag": "markdown", "content": "远程卡片样张",
                                 "behaviors": [{"type": "open_url", "default_url": "https://example.invalid"}]}]).encode()
        fake_link.get_file.return_value = card_json
        with mock.patch.object(question_samples.device_files, "look", return_value=[{
            "exists": True, "is_file": True, "denied": False, "realpath": "/work/card.json", "size": len(card_json),
        }]), mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link):
            card_res = question_samples.read_remote_card(ctx, "/work/card.json", 0)
        self.assertIn("elements", card_res)
        self.assertNotIn("behaviors", json.dumps(card_res))


class WebProjectionHotCacheAndMaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def test_web_pairing_async_pending_to_uploaded_and_feishu_compatibility(self):
        img_a = self.root / "a.png"
        _make_png(img_a, size=(480, 300))
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-1", device="")
        questions = question_samples.carry_for_turn(ctx, [{
            "id": "q1",
            "kind": "decision",
            "question": "网页样张用哪版？",
            "evidence": "P90 降到 5 分钟内",
            "cost": "不选要跳飞书",
            "plan_url": "https://docs.example.com/docx/SamplePlan",
            "options": [
                {"label": "方案 A（推荐）", "description": "网格对比，不选要跳飞书", "sample": {"path": str(img_a), "caption": "浅色 1440"}},
                {"label": "方案 B", "description": "无图方案"},
            ],
        }])
        row = {
            "token": "0123456789abcdef",
            "status": "pending",
            "topic_id": "topic-1",
            "chat_id": "oc_1",
            "job_id": 7,
            "card_id": "card_1",
            "question_message_id": "om_1",
            "blocking": True,
            "created_at": time.time(),
            "questions": questions,
        }
        imgs = web_images.WebImages(self.state)
        now = time.time()
        # Before upload: non-blocking pending state & queued into images.pending.
        first = web_pairing.question(row, "topic-1", 1, state=self.state, images=imgs, now=now)
        self.assertIsNotNone(first)
        q0 = first["questions"][0]
        self.assertEqual(q0["kind"], "decision")
        self.assertEqual(q0["decision_pack"]["evidence"], "P90 降到 5 分钟内")
        self.assertEqual(q0["decision_pack"]["plan_url"], "https://docs.example.com/docx/SamplePlan")
        s0 = q0["options"][0]["sample"]
        self.assertEqual(s0["kind"], "image")
        self.assertTrue(s0["pending"])
        self.assertEqual(len(imgs.pending), 1)
        self.assertNotIn(str(self.root), json.dumps(first, ensure_ascii=False))

        # Simulate WebImages upload completion -> emits real image_id with zero local path.
        fake_client = mock.Mock()
        fake_client.request.return_value = {"ok": True}
        fake_client.image_bytes.return_value = 512 * 1024
        uploaded_topics = imgs.upload(fake_client, now)
        self.assertEqual(uploaded_topics, {"topic-1"})

        second = web_pairing.question(row, "topic-1", 1, state=self.state, images=imgs, now=now)
        s0_after = second["questions"][0]["options"][0]["sample"]
        self.assertEqual(s0_after["kind"], "image")
        self.assertNotIn("pending", s0_after)
        self.assertRegex(s0_after["image_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(s0_after["w"], 480)
        self.assertEqual(s0_after["h"], 300)

        # Feishu card renders compact web pointer note without breaking card budgets.
        card = question_cards.question_card(row, "T9", "样张测试")
        card_text = json.dumps(card, ensure_ascii=False)
        self.assertIn(question_cards.SAMPLE_IMAGE_NOTE, card_text)
        self.assertLessEqual(ui_samples.nodes(card), question_cards.CARD_NODES)

    def test_owner_question_scrubs_decision_pack_text_without_touching_plan_url(self):
        made = {
            "questions": [{
                "id": "q1",
                "kind": "decision",
                "question": "按哪版做？",
                "options": [{"label": "A", "description": "说明", "sample": {"kind": "image", "caption": "备注", "image_id": "a" * 32}}],
                "decision_pack": {
                    "background": "背景文字",
                    "evidence": "实测依据",
                    "cost": "代价文字",
                    "plan_url": "https://docs.example.com/docx/Abc123",
                    "plan_title": "详细方案",
                },
            }],
        }
        cleaned = web_collect.owner_question(self.state, "oc_1", made)
        self.assertEqual(cleaned["questions"][0]["decision_pack"]["plan_url"], "https://docs.example.com/docx/Abc123")

    def test_hot_inputs_invalidates_when_sample_image_finishes_uploading(self):
        img_a = self.root / "hot.png"
        _make_png(img_a)
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-hot", device="")
        questions = question_samples.carry_for_turn(ctx, [{
            "id": "q1",
            "kind": "decision",
            "question": "哪版好？",
            "options": [{"label": "A（推荐）", "sample": str(img_a)}, {"label": "B"}],
        }])
        q_dir = self.state / "questions"
        q_dir.mkdir(parents=True)
        (q_dir / "tok1.json").write_text(json.dumps({
            "token": "tok1", "status": "pending", "topic_id": "topic-hot", "chat_id": "oc_1",
            "job_id": 1, "questions": questions, "created_at": time.time(),
        }))
        (self.state / "topics" / "topic-hot").mkdir(parents=True)
        shared = web_collect.Shared()
        imgs = web_images.WebImages(self.state)
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state), images=imgs, shared=shared)
        records = [{"key": "j1", "job_id": 1, "status": "waiting_user", "timings": {"execution_finished": time.time()}}]

        before = collector.hot_inputs(self.state, "oc_1", "topic-hot", records)
        self.assertIsNotNone(before)
        shared.images_gen += 1
        after = collector.hot_inputs(self.state, "oc_1", "topic-hot", records)
        self.assertNotEqual(before, after)

    def test_maintenance_cleans_expired_and_orphan_samples_while_protecting_active(self):
        now = time.time()
        img_active = self.root / "active.png"
        img_old = self.root / "old.png"
        img_orphan = self.root / "orphan.png"
        _make_png(img_active, color=(10, 20, 30))
        _make_png(img_old, color=(40, 50, 60))
        _make_png(img_orphan, color=(70, 80, 90))

        (self.state / "topics" / "topic-live").mkdir(parents=True)
        s_active = question_samples.stage_local_image(self.state, "topic-live", str(img_active))
        s_old = question_samples.stage_local_image(self.state, "topic-live", str(img_old))
        s_orphan = question_samples.stage_local_image(self.state, "topic-deleted", str(img_orphan))

        p_active = question_samples.resolve_cached(self.state, s_active["cache"])
        p_old = question_samples.resolve_cached(self.state, s_old["cache"])
        p_orphan = question_samples.resolve_cached(self.state, s_orphan["cache"])
        self.assertIsNotNone(p_active)
        self.assertIsNotNone(p_old)
        self.assertIsNotNone(p_orphan)

        # Register active pending question referencing s_active.
        q_dir = self.state / "questions"
        q_dir.mkdir(parents=True)
        (q_dir / "activeq.json").write_text(json.dumps({
            "token": "activeq", "status": "pending", "topic_id": "topic-live", "chat_id": "oc_1",
            "questions": [{"id": "q1", "question": "选？", "options": [{"label": "A", "sample": s_active}]}],
        }))

        # Advance maintenance clock by 20 days (POSIX utime updates ctime to wall-clock now):
        # active (referenced by pending question) MUST stay; unreferenced old (20d) & orphan (deleted topic) MUST go.
        later = now + 20 * DAY
        rule = maintenance_rules.QUESTION_SAMPLES
        self.assertIn(rule, maintenance_rules.RULES)
        self.assertIn(rule, maintenance_rules.CLEANUP)
        self.assertIn(rule, maintenance_rules.DRY_RUN)
        run = maintenance_rules.Run(self.state, later, 30)
        selected = rule.select(run)
        plan = {rule.keys[0]: selected}
        rule.apply(run, plan)
        removed = set(selected)
        self.assertNotIn(str(p_active), removed)
        self.assertIn(str(p_old), removed)
        self.assertIn(str(p_orphan), removed)
        self.assertTrue(p_active.exists())
        self.assertFalse(p_old.exists())
        self.assertFalse(p_orphan.exists())
        self.assertFalse((question_samples.cache_root(self.state) / "topic-deleted").exists())
        self.assertEqual(maintenance_rules.QUESTION_SAMPLE_DAYS, 14)


if __name__ == "__main__":
    unittest.main()
