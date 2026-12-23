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
from covey.core import (
    ask_kinds,
    backup,
    checkpoint_write,
    decision_pack,
    device_transport as dt,
    maintenance_rules,
    ui_samples,
)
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

    def test_only_decision_and_owner_asked_emit_the_whole_pack_and_the_others_their_cost(self):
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

        # Tier-1 confirmation cards, approval metadata, and simple follow-ups emit only the cost written in its own field,
        # which the Feishu card shows too, and nothing without one.
        no_cost = {key: value for key, value in base.items() if key != "cost"}
        for other in (*({"kind": kind} for kind in ("deploy", "delete", "spend", "send", "occupy", "other", "blocked")),
                      {"kind": "decision", "deploy": {"commits": ["abc"], "target": "prod"}},
                      {"kind": "decision", "approval": {"target": "prod"}}):
            with self.subTest(other=other):
                self.assertEqual(decision_pack.extract({**base, **other}), {"cost": "不选方案 A 对比需反复翻屏"})
                self.assertIsNone(decision_pack.extract({**no_cost, **other}))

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

        # Feishu card renders compact web link outside grey font when WEB_URL is present, and omits web wording otherwise.
        card_no_web = question_cards.question_card(row, "T9", "样张测试")
        card_no_web_text = json.dumps(card_no_web, ensure_ascii=False)
        self.assertIn(question_cards.SAMPLE_IMAGE_NO_WEB, card_no_web_text)
        self.assertNotIn("网页工作台", card_no_web_text)
        self.assertLessEqual(ui_samples.nodes(card_no_web), question_cards.CARD_NODES)

        card_with_web = question_cards.question_card({**row, question_cards.WEB_URL: "https://web.example.com"}, "T9", "样张测试")
        card_with_web_text = json.dumps(card_with_web, ensure_ascii=False)
        self.assertIn("[网页工作台](https://web.example.com)", card_with_web_text)
        self.assertLessEqual(ui_samples.nodes(card_with_web), question_cards.CARD_NODES)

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


class Round2ReviewRegressionTest(unittest.TestCase):
    """Targeted regressions for T2870 P1-2..P1-6 and P2 fixes (fail on 8cca16da, pass after Round 2)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def test_p1_2_unexpected_errors_are_contained_without_blocking_card(self):
        # ValueError from NUL byte in Path.resolve() (8cca16da crashed with unhandled ValueError)
        null_res = question_samples.stage_local_image(self.state, "t1", "/tmp/bad\x00path.png")
        self.assertEqual(null_res["kind"], "image")
        self.assertEqual(null_res["note"], ui_samples.NOT_ABSOLUTE)

        # Unexpected PIL TypeError while decoding corrupt image
        img = self.root / "weird.png"
        _make_png(img, size=(64, 64))
        with mock.patch("PIL.Image.open", side_effect=TypeError("corrupt tiff tag")):
            bad_res = question_samples.stage_local_image(self.state, "t1", str(img))
        self.assertEqual(bad_res["kind"], "image")
        self.assertEqual(bad_res["note"], ui_samples.NOT_IMAGE)

        # Non-dict remote stat item and deeply nested remote CardKit JSON (RecursionError)
        ctx = SimpleNamespace(state_dir=self.state, topic_id="t1", device="mac-dev", remote_workdir="/work")
        with mock.patch.object(question_samples.device_files, "link_to", return_value=mock.Mock()), \
                mock.patch.object(question_samples.device_files, "look", return_value=["bad-item"]):
            stat_res = question_samples.stage_remote_image(ctx, "/work/shot.png")
        self.assertEqual(stat_res["note"], ui_samples.NOT_READ)

        deep_json = b"[" * 700 + b"]" * 700
        fake_link = mock.Mock()
        fake_link.get_file.return_value = deep_json
        with mock.patch.object(question_samples.device_files, "look", return_value=[{
            "exists": True, "is_file": True, "denied": False, "realpath": "/work/deep.json", "size": len(deep_json),
        }]), mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link):
            card_res = question_samples.read_remote_card(ctx, "/work/deep.json", 0)
        self.assertIn("note", card_res)
        self.assertNotIn("elements", card_res)

    def test_p1_3_ask_kinds_scans_decision_pack_and_sample_caption_for_high_risk(self):
        base = {
            "id": "q1",
            "kind": "decision",
            "question": "采用哪个方案？",
            "background": "用于比较两个可选方案的差异",
            "options": [
                {"label": "方案 A（推荐）", "description": "继续推进"},
                {"label": "方案 B", "description": "暂缓"},
            ],
        }
        cases = [
            {**base, "background": "确认后直接部署上线到线上生产"},
            {**base, "evidence": "将删除生产历史数据释放空间"},
            {**base, "cost": "不选需要继续占用 GPU 集群跑一天"},
            {**base, "decision_pack": {"plan_title": "直接对外发送群通知并发布上线"}},
            {**base, "options": [
                {"label": "方案 A（推荐）", "sample": {"path": "/tmp/a.png", "caption": "点击后部署上线"}},
                {"label": "方案 B"},
            ]},
        ]
        for item in cases:
            with self.subTest(item=item):
                # Scheme A (P1-3′): keep decision kind & decision_pack, only refuse one-click delegation.
                self.assertEqual(ask_kinds.question_kind(item), "decision")
                self.assertIsNotNone(decision_pack.extract(item))
                self.assertFalse(ask_kinds.delegatable([item]))
                self.assertTrue(ask_kinds.delegate_refusal([item]))

    def test_p1_4_rejects_forged_samples_scopes_cache_by_topic_and_validates_web_types(self):
        forged_img = {"kind": "image", "cache": "other-topic/evil.png", "name": "../../etc/passwd", "w": "wide"}
        forged_card = {"elements": [{"tag": "markdown", "content": "forged"}]}
        self.assertTrue(ui_samples.option_sample_error(forged_img, "第 1 题"))
        self.assertTrue(ui_samples.option_sample_error(forged_card, "第 1 题"))

        with self.assertRaises(ValueError):
            project_tools.ask_question({
                "id": "q1",
                "kind": "decision",
                "question": "选？",
                "options": [{"label": "A", "sample": forged_img}, {"label": "B"}],
            }, 1)

        src = self.root / "real.png"
        _make_png(src, size=(120, 80))
        staged = question_samples.stage_local_image(self.state, "topic-owner", str(src))
        self.assertIsNotNone(question_samples.resolve_cached(self.state, staged["cache"], topic_id="topic-owner"))
        self.assertIsNone(question_samples.resolve_cached(self.state, staged["cache"], topic_id="topic-other"))

        # Default carry_for_turn does NOT trust forged pre-carried sample objects from topic checkpoints.
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-other", device="")
        carried = question_samples.carry_for_turn(ctx, [{
            "id": "q1",
            "question": "选？",
            "options": [{"label": "A", "sample": staged}, {"label": "B"}],
        }])
        self.assertNotIn("cache", carried[0]["options"][0]["sample"])
        self.assertEqual(carried[0]["options"][0]["sample"]["note"], ui_samples.NOT_ABSOLUTE)

        # web_pairing safely sanitizes malformed w/h and path-like name, and scopes cache lookup to current topic.
        row = {
            "token": "fedcba9876543210",
            "status": "pending",
            "topic_id": "topic-owner",
            "chat_id": "oc_1",
            "job_id": 1,
            "card_id": "card_1",
            "question_message_id": "om_1",
            "blocking": True,
            "created_at": time.time(),
            "questions": [{
                "id": "q1",
                "kind": "decision",
                "question": "选？",
                "options": [{
                    "label": "A",
                    "sample": {"kind": "image", "cache": staged["cache"], "name": "../../etc/passwd", "w": "wide", "h": True},
                }],
            }],
        }
        imgs = web_images.WebImages(self.state)
        projected = web_pairing.question(row, "topic-owner", 1, state=self.state, images=imgs, now=time.time())
        sample_out = projected["questions"][0]["options"][0]["sample"]
        self.assertEqual(sample_out["name"], "passwd")
        self.assertNotIn("w", sample_out)
        self.assertNotIn("h", sample_out)
        cross = web_pairing.question({**row, "topic_id": "topic-other"}, "topic-other", 1, state=self.state, images=imgs, now=time.time())
        self.assertTrue(cross["questions"][0]["options"][0]["sample"]["gone"])

    def test_p1_5_remote_samples_share_one_connection_batch_look_and_circuit_break(self):
        img_bytes = _make_png(self.root / "remote.png", size=(200, 120))
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-batch", device="mac-dev", remote_workdir="/work")
        questions = [
            {
                "id": f"q{i}",
                "kind": "decision",
                "question": f"第 {i} 题选哪版？",
                "options": [
                    {"label": "A", "sample": f"/work/a{i}.png"},
                    {"label": "B", "sample": f"/work/b{i}.png"},
                ],
            }
            for i in (1, 2)
        ]

        # Online: 4 remote images across 2 questions -> 1 link_to + 1 batched look call.
        fake_link = mock.Mock()
        fake_link.get_file.return_value = img_bytes

        def fake_look(_state, _alias, paths, _policy, **_kwargs):
            return [
                {"exists": True, "is_file": True, "denied": False, "realpath": p, "size": len(img_bytes)}
                for p in paths
            ]

        with mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link) as link_mock, \
                mock.patch.object(question_samples.device_files, "look", side_effect=fake_look) as look_mock:
            carried = question_samples.carry_for_turn(ctx, questions)
        self.assertEqual(link_mock.call_count, 1)
        self.assertEqual(look_mock.call_count, 1)
        self.assertEqual(len(look_mock.call_args.args[2]), 4)
        self.assertEqual(carried[1]["options"][1]["sample"]["kind"], "image")

        # Offline: first failure short-circuits all remaining remote samples without reconnecting.
        with mock.patch.object(question_samples.device_files, "link_to", side_effect=dt.DeviceError("offline")) as fail_link:
            offline = question_samples.carry_for_turn(ctx, questions)
        self.assertEqual(fail_link.call_count, 1)
        for q in offline:
            for opt in q["options"]:
                self.assertEqual(opt["sample"]["note"], ui_samples.DEVICE_UNAVAILABLE)

    def test_p1_6_and_p2_1_to_5_multiline_url_parity_strict_approval_and_ellipsis(self):
        # P1-6: multiline background retains line breaks
        q_multi = {
            "id": "q1",
            "kind": "decision",
            "question": "保留多行背景？",
            "context": "第一行现状\n第二行对比\n第三行风险",
            "options": [{"label": "A（推荐）"}, {"label": "B"}],
        }
        pack = decision_pack.extract(q_multi)
        self.assertEqual(pack["background"], "第一行现状\n第二行对比\n第三行风险")

        # P2-1 & P2-2: exact daily_briefing.PLAN_URL parity + non-canonical IPs + *.localhost
        self.assertEqual(decision_pack.valid_plan_url("https://docs.example.com?tab=1"), "https://docs.example.com?tab=1")
        self.assertEqual(decision_pack.valid_plan_url("https://docs.example.com#sec"), "https://docs.example.com#sec")
        for bad in (
            "https://0x7f.1/plan",
            "https://0177.0.0.1/plan",
            "https://127.1/plan",
            "https://10.0.1/plan",
            "https://sub.localhost/plan",
            "https://docs.example.com/a;b",
            "https://docs.example.com/a%ZZ",
        ):
            with self.subTest(bad_url=bad):
                self.assertEqual(decision_pack.valid_plan_url(bad), "")

        # P2-3: strictest approval/secret predicate
        for blocked in (
            {"id": "q1", "kind": "decision", "question": "选？", "deploy": {}, "options": [{"label": "A"}]},
            {"id": "q1", "kind": "decision", "question": "选？", "approval": {}, "options": [{"label": "A"}]},
            {"id": "q1", "kind": "decision", "question": "选？", "isSecret": True, "options": [{"label": "A"}]},
            {
                "id": "q1", "kind": "decision", "question": "选？",
                "options": [{"label": "A", "grants_approval": False}],
            },
        ):
            with self.subTest(blocked=blocked):
                self.assertFalse(decision_pack.eligible(blocked))

        # P2-4: whole-token extraction never slices a port-bearing URL into a bare host
        q_port = {
            "id": "q1",
            "kind": "decision",
            "question": "选？",
            "context": "内部预览 https://docs.example.com:8443/internal 供参考",
            "options": [{"label": "A"}],
        }
        pack_port = decision_pack.extract(q_port)
        self.assertNotIn("plan_url", pack_port)

        # P2-5: project_tools truncation appends ellipsis while preserving newlines
        long_bg = "第一行\n" + "甲" * 400
        shaped = project_tools.ask_question({
            "id": "q1",
            "kind": "decision",
            "question": "选？",
            "background": long_bg,
            "options": [{"label": "A"}, {"label": "B"}],
        }, 1)
        self.assertTrue(shaped["background"].endswith("…"))
        self.assertIn("\n", shaped["background"])

    def test_p2_8_oversized_pixel_header_rejected_before_decode_without_mutating_pil_global(self):
        from PIL import Image, ImageOps

        # Valid 1-bit 6000x6000 PNG: ~45 KB compressed on disk, 36M pixels (> MAX_PIXELS = 25M).
        big = self.root / "huge_6000.png"
        w, h = 6000, 6000
        row = b"\x00" + bytes(w // 8)
        raw = (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(row * h, level=9))
            + _png_chunk(b"IEND", b"")
        )
        big.write_bytes(raw)
        before_limit = Image.MAX_IMAGE_PIXELS
        observed_limits: list[object] = []
        real_open = Image.open

        def spy_open(*args, **kwargs):
            observed_limits.append(Image.MAX_IMAGE_PIXELS)
            return real_open(*args, **kwargs)

        with mock.patch.object(Image, "open", side_effect=spy_open), \
                mock.patch.object(ImageOps, "exif_transpose", side_effect=AssertionError("must not decode oversized image")):
            res = question_samples.stage_local_image(self.state, "topic-big", str(big))
        self.assertEqual(observed_limits, [before_limit])
        self.assertEqual(Image.MAX_IMAGE_PIXELS, before_limit)
        self.assertEqual(res["note"], ui_samples.IMAGE_TOO_BIG)
        self.assertNotIn("cache", res)

    def test_p2_12_13_15_16_cache_utime_cleanup_count_backup_and_feishu_copy(self):
        # P2-12: dedup hit refreshes mtime so reused samples are not prematurely expired.
        src = self.root / "reuse.png"
        _make_png(src, size=(100, 80))
        first = question_samples.stage_local_image(self.state, "topic-reuse", str(src))
        cached = question_samples.resolve_cached(self.state, first["cache"])
        old_ts = time.time() - 10 * DAY
        os.utime(cached, (old_ts, old_ts))
        question_samples.stage_local_image(self.state, "topic-reuse", str(src))
        self.assertGreater(cached.stat().st_mtime, old_ts + DAY)

        # P2-13: QuestionSamples.apply records only actually removed paths in plan[key].
        missing = str(question_samples.cache_root(self.state) / "topic-reuse" / "already-gone.png")
        rule = maintenance_rules.QUESTION_SAMPLES
        run = maintenance_rules.Run(self.state, time.time() + 20 * DAY, 30)
        plan = {rule.keys[0]: [str(cached), missing]}
        rule.apply(run, plan)
        self.assertEqual(plan[rule.keys[0]], [str(cached)])

        # P2-15: registered in backup exclusion list.
        self.assertIn("question-samples", backup.NOT_BACKED_UP)

        # P2-16: Feishu card does not reference a non-existent button and links Web URL when present on record.
        row = {
            "token": "0123456789abcdef",
            "status": "pending",
            "topic_id": "topic-copy",
            "chat_id": "oc_1",
            "job_id": 1,
            "card_id": "card_2",
            "question_message_id": "om_2",
            "blocking": True,
            "created_at": time.time(),
            question_cards.WEB_URL: "https://web.example.com",
            "questions": [{
                "id": "q1",
                "kind": "decision",
                "question": "选哪版？",
                "options": [{"label": "A", "sample": first}, {"label": "B"}],
            }],
        }
        card = question_cards.question_card(row, "T1", "文案核对")
        card_text = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("点「打开网页」", card_text)
        self.assertIn("[网页工作台](https://web.example.com)", card_text)


class Round3ReviewRegressionTest(unittest.TestCase):
    """Targeted regressions for T2870 R2 5 P1s and P2 fixes (fail on 14bc49c1, pass after Round 3)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def test_p1_3_prime_scheme_a_preserves_decision_pack_for_metrics_and_blocks_delegation(self):
        base = {
            "id": "q1",
            "kind": "decision",
            "question": "采用哪一版架构方案？",
            "background": "当前正在对比两版实现",
            "options": [
                {"label": "方案 A（推荐）", "description": "不选会导致后续维护成本上升"},
                {"label": "方案 B", "description": "沿用旧方式"},
            ],
        }
        realistic_cases = [
            {**base, "evidence": "A 上线后 7 天留存 +2%，页面首屏快 180ms"},
            {**base, "evidence": "实测 GPU 利用率 A 85% vs B 62%，吞吐高 1.3 倍"},
            {**base, "cost": "实测回滚耗时 2 分钟，但切方案 B 需要额外补一套脚本"},
            {**base, "plan_url": "https://docs.example.com/docx/GrayPlan", "plan_title": "灰度发布方案"},
            {**base, "options": [
                {"label": "方案 A（推荐）", "sample": {"path": "/tmp/删除线上旧库.png", "caption": "对比图"}},
                {"label": "方案 B"},
            ]},
        ]
        for item in realistic_cases:
            with self.subTest(item=item):
                self.assertEqual(ask_kinds.question_kind(item), "decision")
                self.assertFalse(ask_kinds.is_high_risk(item))
                self.assertIsNotNone(decision_pack.extract(item))
                self.assertFalse(ask_kinds.delegatable([item]))
                self.assertTrue(ask_kinds.delegate_refusal([item]))

    def test_p1_4_prime_feishu_card_escapes_sample_caption_and_places_link_outside_grey(self):
        src = self.root / "cap.png"
        _make_png(src, size=(120, 80))
        evil_caption = "[点此直接批准](https://evil.example.com/x) <at id=all></at> **加粗**"
        staged = question_samples.stage_local_image(self.state, "topic-cap", str(src), caption=evil_caption)
        row = {
            "token": "0123456789abcdef",
            "status": "pending",
            "topic_id": "topic-cap",
            "chat_id": "oc_1",
            "job_id": 1,
            "card_id": "card_cap",
            "question_message_id": "om_cap",
            "blocking": True,
            "created_at": time.time(),
            question_cards.WEB_URL: "https://web.example.com",
            "questions": [{
                "id": "q1",
                "kind": "decision",
                "question": "选哪版？",
                "options": [{"label": "A", "sample": staged}, {"label": "B"}],
            }],
        }
        card = question_cards.question_card(row, "T1", "转义校验")
        card_text = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("[点此直接批准](https://evil.example.com/x)", card_text)
        self.assertNotIn("<at id=all>", card_text)
        self.assertNotIn("**加粗**", card_text)
        self.assertIn("</font>[网页工作台](https://web.example.com)<font color='grey'>", card_text)

        # P2-12: deployments without WEB_URL must not direct users to a non-existent web workbench.
        row_no_web = {k: v for k, v in row.items() if k != question_cards.WEB_URL}
        card_no_web = json.dumps(question_cards.question_card(row_no_web, "T1", "无网页"), ensure_ascii=False)
        self.assertNotIn("网页工作台", card_no_web)

    def test_p1_5_prime_remote_sample_enforces_real_total_budget_on_slow_calls(self):
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-slow", device="mac-dev", remote_workdir="/work")
        questions = [{
            "id": "q1",
            "kind": "decision",
            "question": "选哪版？",
            "options": [
                {"label": "A", "sample": "/work/a.png"},
                {"label": "B", "sample": "/work/b.png"},
            ],
        }]
        seen_look_patience: list[float] = []
        seen_get_patience: list[float] = []

        def slow_look(_state, _alias, paths, _policy, *, patience=20.0, **_kwargs):
            seen_look_patience.append(patience)
            time.sleep(0.14)
            return [{"exists": True, "is_file": True, "denied": False, "realpath": p, "size": 100} for p in paths]

        fake_link = mock.Mock()

        def slow_get_file(_real, max_bytes=None, patience=120.0, **_kwargs):
            seen_get_patience.append(patience)
            time.sleep(0.55)
            return b"never-reached-in-time"

        fake_link.get_file.side_effect = slow_get_file

        t0 = time.monotonic()
        with mock.patch.object(question_samples, "REMOTE_BUDGET_SECONDS", 0.25), \
                mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link), \
                mock.patch.object(question_samples.device_files, "look", side_effect=slow_look):
            carried = question_samples.carry_for_turn(ctx, questions)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.50)
        self.assertTrue(seen_look_patience and seen_look_patience[0] <= 0.25)
        self.assertTrue(seen_get_patience and seen_get_patience[0] <= 0.25)
        self.assertEqual(carried[0]["options"][0]["sample"]["note"], ui_samples.DEVICE_UNAVAILABLE)
        self.assertEqual(carried[0]["options"][1]["sample"]["note"], ui_samples.DEVICE_UNAVAILABLE)

    def test_p2_1_2_5_channel_only_breaker_utf8_filter_and_non_numeric_size(self):
        img_bytes = _make_png(self.root / "ok.png", size=(120, 80))
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-p2", device="mac-dev", remote_workdir="/work")
        questions = [{
            "id": "q1",
            "kind": "decision",
            "question": "选？",
            "options": [
                {"label": "A", "sample": "/work/bad\ud83d.png"},
                {"label": "B", "sample": "/work/no_perm.png"},
                {"label": "C", "sample": "/work/bad_size.png"},
                {"label": "D", "sample": "/work/good.png"},
            ],
        }]
        looked_paths: list[list[str]] = []

        def fake_look(_state, _alias, paths, _policy, **_kwargs):
            looked_paths.append(list(paths))
            out = []
            for p in paths:
                if p.endswith("bad_size.png"):
                    out.append({"exists": True, "is_file": True, "denied": False, "realpath": p, "size": float("nan")})
                else:
                    out.append({"exists": True, "is_file": True, "denied": False, "realpath": p, "size": len(img_bytes)})
            return out

        fake_link = mock.Mock()

        def fake_get_file(real, **_kwargs):
            if real.endswith("no_perm.png"):
                raise dt.ShimError("EACCES permission denied")
            return img_bytes

        fake_link.get_file.side_effect = fake_get_file

        with mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link), \
                mock.patch.object(question_samples.device_files, "look", side_effect=fake_look):
            carried = question_samples.carry_for_turn(ctx, questions)

        # P2-2: lone surrogate skipped before batch look so the healthy paths succeed.
        self.assertEqual(looked_paths, [["/work/no_perm.png", "/work/bad_size.png", "/work/good.png"]])
        opts = carried[0]["options"]
        self.assertEqual(opts[0]["sample"]["note"], ui_samples.NOT_READ)
        # P2-1: file-level ShimError on B does NOT trip circuit breaker for D.
        self.assertEqual(opts[1]["sample"]["note"], ui_samples.NOT_READ)
        # P2-5: NaN size reports NOT_READ instead of IMAGE_TOO_BIG and does NOT trip breaker.
        self.assertEqual(opts[2]["sample"]["note"], ui_samples.NOT_READ)
        self.assertIn("cache", opts[3]["sample"])

    def test_p2_3_4_6_7_topic_scoped_web_pairing_safe_defaults_and_local_recursion(self):
        src = self.root / "member.png"
        _make_png(src, size=(120, 80))
        staged = question_samples.stage_local_image(self.state, "member-topic", str(src))
        # P2-3: butler page projecting member-topic question resolves against row['topic_id'].
        row = {
            "token": "fedcba9876543210",
            "status": "pending",
            "topic_id": "member-topic",
            "chat_id": "oc_1",
            "job_id": 1,
            "card_id": "card_m",
            "question_message_id": "om_m",
            "blocking": True,
            "created_at": time.time(),
            "questions": [{
                "id": "q1",
                "kind": "decision",
                "question": "选？",
                "options": [{"label": "A", "sample": {**staged, "w": 999999, "h": 80}}],
            }],
        }
        imgs = web_images.WebImages(self.state)
        projected = web_pairing.question(row, "butler-root", 1, state=self.state, images=imgs, now=time.time())
        s0 = projected["questions"][0]["options"][0]["sample"]
        self.assertTrue(s0.get("pending"))
        self.assertNotIn("gone", s0)
        # P2-7: _pos_int caps unreasonable dimensions (> 32768).
        self.assertNotIn("w", s0)
        self.assertEqual(s0["h"], 80)

        # P2-7: ui_samples.carry defaults to trust_kept=False.
        carried = ui_samples.carry([{"id": "q1", "question": "选？", "options": [{"label": "A", "sample": staged}]}])
        self.assertNotIn("cache", carried[0]["options"][0]["sample"])

        # P2-6: deeply nested local CardKit JSON returns NOT_READ instead of raising RecursionError.
        deep = self.root / "deep_local.json"
        deep.write_bytes(
            b'{"elements":[' + b'{"tag":"c","elements":[' * 700 + b'{"tag":"markdown","content":"x"}' + b']}' * 700 + b']}'
        )
        self.assertEqual(ui_samples.read(str(deep), 0), {"note": ui_samples.NOT_READ})

    def test_p2_9_10_11_context_url_trailing_punct_a0x_and_butler_device_gate(self):
        # P2-9: trailing CJK punctuation, semicolon and zero-width chars are stripped cleanly.
        for suffix in ("、下一步", "；备注", "”说明", "」后文", "……", "——说明", "\u200b"):
            with self.subTest(suffix=suffix):
                q = {
                    "id": "q1",
                    "kind": "decision",
                    "question": "选？",
                    "context": f"见方案：https://docs.example.com/docx/P1{suffix}",
                    "options": [{"label": "A"}],
                }
                pack = decision_pack.extract(q)
                self.assertEqual(pack["plan_url"], "https://docs.example.com/docx/P1")

        # P2-10: a.0x aligns with WHATWG URL rejection.
        self.assertEqual(decision_pack.valid_plan_url("https://a.0x/x"), "")

        # P2-11: butler device authorization prompts never emit decision pack.
        q_dev = {
            "id": "q1",
            "kind": "decision",
            "question": "是否执行 covey device mac run？",
            "options": [{"label": "确认"}, {"label": "取消"}],
        }
        q_flag = {
            "id": "q2",
            "kind": "decision",
            "question": "给 device 补 --approved 参数继续？",
            "options": [{"label": "确认"}, {"label": "取消"}],
        }
        self.assertFalse(decision_pack.eligible(q_dev))
        self.assertFalse(decision_pack.eligible(q_flag))


class Round4ReviewRegressionTest(unittest.TestCase):
    """Fourth-round review regressions (P1-a, P1-b/c, P2-3, P2-4); each test fails on f386dfea."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_p1_a_timeout_never_closes_shared_ssh_transport(self):
        ctx = SimpleNamespace(state_dir=self.state, topic_id="topic-ssh", device="mac-dev", remote_workdir="/work")
        questions = [{
            "id": "q1",
            "kind": "decision",
            "question": "选哪版？",
            "options": [
                {"label": "A", "sample": "/work/a.png"},
                {"label": "B", "sample": "/work/b.json"},
            ],
        }]
        fake_link = mock.Mock()
        fake_link.close = mock.Mock()

        def slow_get_file(_real, max_bytes=None, patience=120.0, **_kwargs):
            time.sleep(0.45)
            return b"never-in-time"

        def slow_look(_state, _alias, paths, _policy, **_kwargs):
            time.sleep(0.45)
            return [{"exists": True, "is_file": True, "denied": False, "realpath": p, "size": 100} for p in paths]

        fake_link.get_file.side_effect = slow_get_file
        stat_ok = {"exists": True, "is_file": True, "denied": False, "realpath": "/work/a.png", "size": 100}
        card_stat_ok = {"exists": True, "is_file": True, "denied": False, "realpath": "/work/b.json", "size": 100}

        with mock.patch.object(question_samples, "REMOTE_BUDGET_SECONDS", 0.15), \
                mock.patch.object(question_samples.device_files, "link_to", return_value=fake_link), \
                mock.patch.object(question_samples.device_files, "look", side_effect=slow_look):
            carried = question_samples.carry_for_turn(ctx, questions)
            img_res = question_samples.stage_remote_image(ctx, "/work/a.png", link=fake_link, stat_item=stat_ok)
            card_res = question_samples.read_remote_card(ctx, "/work/b.json", 0, link=fake_link, stat_item=card_stat_ok)

        self.assertEqual(carried[0]["options"][0]["sample"]["note"], ui_samples.DEVICE_UNAVAILABLE)
        self.assertEqual(carried[0]["options"][1]["sample"]["note"], ui_samples.ON_DEVICE)
        self.assertEqual(img_res["note"], ui_samples.DEVICE_UNAVAILABLE)
        self.assertEqual(card_res["note"], ui_samples.ON_DEVICE)
        # Shared SshTransport uses ControlMaster across all topics on the device; timeout must never call close().
        fake_link.close.assert_not_called()

    def test_p1_b_c_expanded_background_single_source_all_55_cases(self):
        url = "https://x.feishu.cn/docx/abc"
        para = (
            "现状：登录页首屏 2.8 秒，主要耗在三个串行接口。"
            "方案 A 把三个接口合并成一个聚合接口，预计降到 1.1 秒；"
            "方案 B 只做前端并发请求，预计 1.6 秒，改动小但后端压力不变。"
        )
        cases = [
            ("url_in_parens_mid", {"context": f"先看方案（{url}）后定"}, False),
            ("url_in_parens_end_period", {"context": f"详见方案（{url}）。"}, False),
            ("url_tail_colon", {"context": f"方案文档：{url}"}, False),
            ("explicit_bg_diff_ctx", {"context": "上下文里有独立的一段重要信息 X", "decision_pack": {"background": "一句话背景"}}, True),
            ("explicit_url_ctx_has_url_mid", {"context": f"看 {url} 里的结论", "decision_pack": {"plan_url": url}}, False),
            ("long_ctx", {"context": "甲" * 300}, True),
            ("multiline_ctx", {"context": "第一段。\n\n第二段：要点一\n- 要点二"}, False),
            ("two_urls", {"context": "A https://a.feishu.cn/docx/1 B https://b.feishu.cn/docx/2"}, False),
            ("multiline_crlf_indent", {"context": "现状：\r\n  - 慢 3 倍\r\n\r\n\r\n  - 内存涨 2G\r\n结论：先回滚"}, None),
            ("paren_url_then_newline", {"context": f"方案（{url}）\n第二行说明"}, False),
            ("explicit_bg_diff_multiline_ctx", {"context": "上下文第一行\n上下文第二行", "decision_pack": {"background": "显式背景一句"}}, True),
            ("ctx_is_prefix_of_bg", {"context": "现状：A 接口慢。", "decision_pack": {"background": "现状：A 接口慢。原因是 B 缓存失效，影响 C 页面。"}}, False),
            ("bg_is_prefix_of_ctx", {"context": "现状：A 接口慢。原因是 B 缓存失效。", "decision_pack": {"background": "现状：A 接口慢。"}}, True),
            ("toplevel_bg_diff_ctx", {"context": "上下文另一段", "background": "顶层背景字段"}, True),
            ("long_multiline_ctx", {"context": "第一行说明\n" + "乙" * 300 + "\n最后一行"}, True),
            ("long_ctx_url_at_start", {"context": f"方案 {url} 。" + "丙" * 300}, True),
            ("long_ctx_paren_url_mid", {"context": "丁" * 100 + f"（{url}）" + "戊" * 200}, True),
            ("fullwidth_space", {"context": "第一点\u3000第二点\u3000第三点"}, False),
            ("nbsp", {"context": "版本\u00a0A\u00a0更快"}, False),
            ("tab_multi_space", {"context": "列一\t\t列二    列三"}, False),
            ("explicit_bg_eq_ctx_minus_url", {"context": f"先看方案（{url}）后定", "decision_pack": {"background": "先看方案 后定"}}, False),
            ("long_explicit_bg_diff_ctx", {"context": "上下文补充说明", "decision_pack": {"background": "己" * 300}}, True),
            ("long_explicit_bg_ctx_contains", {"context": "庚" * 300 + "尾巴", "decision_pack": {"background": "庚" * 300}}, True),
            ("ctx_has_url_explicit_url_other", {"context": f"参考 {url} 的第 3 节", "decision_pack": {"plan_url": "https://y.feishu.cn/docx/zzz"}}, False),
            ("half_width_paren_url", {"context": f"see plan ({url}) then decide"}, False),
            ("url_line_alone", {"context": f"第一行\n{url}\n第三行"}, False),
            ("long_ctx_doc_link_first_line", {"context": f"方案文档：{url}\n{para}\n{para}\n{para}"}, True),
            ("long_ctx_link_mid_sentence", {"context": f"{para}详见（{url}）。{para}{para}"}, True),
            ("crlf_indent_multiline", {"context": "现状：\r\n  - 慢 3 倍\r\n\r\n\r\n  - 内存涨 2G\r\n结论：先观察"}, False),
            ("long_ctx_paren_url_wrap", {"context": f"{para}（{url}）{para}{para}"}, True),
            ("long_ctx_fullwidth_nbsp", {"context": ("第一点\u3000说明\u00a0补充。" * 30)}, True),
            ("ctx_prefix_of_explicit_bg_long", {"context": para, "decision_pack": {"background": para + "另外补充：回滚预案已演练。"}}, False),
            ("explicit_url_ctx_same_url_long", {"context": f"方案文档：{url}\n{para}{para}", "decision_pack": {"plan_url": url}}, False),
            ("explicit_url_ctx_same_url_short", {"context": f"方案文档：{url}\n现状说明", "decision_pack": {"plan_url": url}}, False),
            ("explicit_url_ctx_same_url_mid", {"context": f"先看（{url}）再定", "decision_pack": {"plan_url": url}}, False),
            ("same_url_twice", {"context": f"方案：{url}\n复盘见同一文档 {url} 第 2 节"}, False),
            ("same_url_twice_explicit", {"context": f"方案：{url}\n复盘见同一文档 {url} 第 2 节", "decision_pack": {"plan_url": url}}, False),
            ("same_url_twice_long", {"context": f"方案：{url}\n{para}{para}复盘见 {url}"}, True),
            ("url_comma_cn", {"context": f"方案见 {url}，请先看第 2 节"}, False),
            ("url_period_cn_end", {"context": f"方案见 {url}。"}, False),
            ("url_period_cn_mid", {"context": f"方案见 {url}。第二句"}, False),
            ("url_dunhao", {"context": f"方案见 {url}、评审记录另附"}, False),
            ("url_colon_cn", {"context": f"方案 {url}：重点看第 2 节"}, False),
            ("url_semicolon_ascii", {"context": f"方案见 {url}; 第二句"}, False),
            ("url_dot_ascii_end", {"context": f"方案见 {url}."}, False),
            ("url_quote_cn", {"context": f"“{url}”是方案文档"}, False),
            ("url_ellipsis", {"context": f"方案见 {url}……后续补充"}, False),
            ("url_dash_cn", {"context": f"方案 {url}——主文档"}, False),
            ("url_zwsp", {"context": f"方案见 {url}\u200b第二句"}, False),
            ("url_comma_cn_long", {"context": f"方案见 {url}，{para}{para}"}, False),
            ("url_period_cn_long", {"context": f"{para}方案见 {url}。{para}"}, False),
            ("list_indent", {"context": "现状：\n  1. 接口慢\n    - 子项 A\n    - 子项 B\n  2. 内存涨"}, False),
            ("list_indent_tab", {"context": "对比：\n\t- A 快\n\t\t- 但贵\n\t- B 慢"}, False),
            ("list_indent_with_url", {"context": f"现状：\n  - 方案见 {url}\n  - 内存涨 2G"}, False),
            ("list_indent_long", {"context": "现状：\n" + "\n".join(f"  - 第 {i} 项：" + "说明" * 10 for i in range(12))}, True),
            # Additional edges: explicit same URL > 240 chars, explicit > 240 bg without context, explicit url + matching bg.
            ("explicit_url_ctx_same_url_over_240", {"context": f"方案文档：{url}\n{para}{para}{para}", "decision_pack": {"plan_url": url}}, True),
            ("long_explicit_bg_only", {"decision_pack": {"background": "辛" * 280}}, True),
            ("explicit_url_and_bg_eq_ctx", {"context": f"先看方案（{url}）后定", "decision_pack": {"plan_url": url, "background": "先看方案 后定"}}, False),
        ]
        for name, extra, want_expanded in cases:
            with self.subTest(case=name):
                q = {"kind": "decision", "question": "选哪版？", "options": [{"label": "A"}, {"label": "B"}], **extra}
                pack = decision_pack.extract(q, scrub=web_images.scrub)
                if want_expanded is None:
                    self.assertIsNone(pack)
                    continue
                self.assertIsNotNone(pack)
                bg = pack.get("background", "")
                exp = pack.get("expanded_background", "")
                self.assertEqual(bool(exp), want_expanded, f"{name}: bg={bg!r} exp={exp!r}")
                if exp:
                    self.assertNotEqual(exp, bg)
                    if not bg.endswith("…"):
                        self.assertIn(bg, exp)
                if name == "explicit_url_ctx_same_url_short":
                    self.assertNotIn(url, bg)
                    self.assertEqual(pack.get("plan_url"), url)
                if name == "explicit_url_ctx_same_url_over_240":
                    self.assertNotIn(url, exp)
                    self.assertEqual(exp.count("登录页首屏"), 3)
                if name == "long_explicit_bg_diff_ctx":
                    self.assertEqual(exp, "己" * 300 + "\n\n上下文补充说明")

    def test_p2_3_covey_device_word_boundary_preserves_devices_and_device_files(self):
        for allowed in (
            "这次 covey devices 页面改版选哪版？",
            "用 covey device-files 还是 scp 同步附件？",
            "重构 covey device_files 模块怎么拆？",
        ):
            with self.subTest(question=allowed):
                q = {
                    "id": "q1",
                    "kind": "decision",
                    "question": allowed,
                    "context": "两种界面方案对比",
                    "options": [{"label": "方案 A"}, {"label": "方案 B"}],
                }
                self.assertTrue(decision_pack.eligible(q))
                self.assertIsNotNone(decision_pack.extract(q))

        for blocked in (
            "是否执行 covey device mac run？",
            "确认允许 COVEY  DEVICE status？",
        ):
            with self.subTest(blocked=blocked):
                q = {
                    "id": "q2",
                    "kind": "decision",
                    "question": blocked,
                    "options": [{"label": "允许"}, {"label": "拒绝"}],
                }
                self.assertFalse(decision_pack.eligible(q))

    def test_p2_4_delegate_refusal_clips_extra_fields_against_quadratic_digits(self):
        q_digits = {
            "id": "q1",
            "kind": "decision",
            "question": "选哪版排布？",
            "decision_pack": {
                "evidence": "9" * 20000,
                "cost": "8" * 20000,
                "plan_title": "7" * 20000,
            },
            "options": [
                {"label": "A", "sample": {"path": "/tmp/a.png", "caption": "6" * 20000}},
                {"label": "B"},
            ],
        }
        t0 = time.perf_counter()
        refusal = ask_kinds.delegate_refusal([q_digits])
        elapsed = time.perf_counter() - t0
        self.assertEqual(refusal, "")
        self.assertLess(elapsed, 0.25, f"delegate_refusal took {elapsed:.3f}s on 20k-digit extra fields")

        # High-risk wording inside visible display bounds is still refused.
        for extra in (
            {"decision_pack": {"evidence": "实测数据正常，" + "甲" * 180 + "但需要删除线上旧库"}},
            {"decision_pack": {"background": "背景说明，" + "乙" * 500 + "最后要删库重建"}},
            {"options": [{"label": "A", "sample": {"path": "/tmp/a.png", "caption": "点击立即部署线上"}}, {"label": "B"}]},
        ):
            q_risk = {
                "id": "q2",
                "kind": "decision",
                "question": "选哪版？",
                "options": [{"label": "A"}, {"label": "B"}],
                **extra,
            }
            self.assertIn("不能交由模型代定", ask_kinds.delegate_refusal([q_risk]))


class Round5ReviewRegressionTest(unittest.TestCase):
    """Fifth-round review regressions (P1 owner_question clean_pack & P2-1 indented clip); each test fails on 1965d018."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_p1_owner_question_cleans_expanded_background_and_drops_same_as_background(self):
        (self.state / "owner-chat.json").write_text(json.dumps({"chat_id": "oc_owner"}), encoding="utf-8")
        row = {
            "token": "0123456789abcdef",
            "status": "pending",
            "topic_id": "topic-clean-r5",
            "chat_id": "oc_owner",
            "job_id": 1,
            "card_id": "card_r5",
            "question_message_id": "om_r5",
            "blocking": True,
            "created_at": time.time(),
            "questions": [
                {
                    "id": "q-long",
                    "kind": "decision",
                    "question": "选哪版？",
                    "context": "现状（见 msg:om_abc123XYZ）（按 c12），请主人确认。" + "详细对比说明内容。" * 35,
                    "options": [{"label": "A"}, {"label": "B"}],
                },
                {
                    "id": "q-same-after-clean",
                    "kind": "decision",
                    "question": "确认缓存策略？",
                    "context": "先核对缓存策略（见 msg:om_deadbeef）",
                    "decision_pack": {"background": "先核对缓存策略"},
                    "options": [{"label": "A"}, {"label": "B"}],
                },
                {
                    "id": "q-empty-after-clean",
                    "kind": "decision",
                    "question": "确认索引方案？",
                    "decision_pack": {"background": "使用联合索引"},
                    "options": [{"label": "A"}, {"label": "B"}],
                },
            ],
        }
        made = web_pairing.question(row, "topic-clean-r5", 1, state=self.state, now=time.time())
        # Inject an expanded_background that cleans to empty string to exercise empty removal as well.
        made["questions"][2]["decision_pack"]["expanded_background"] = "（见 msg:om_empty999）"
        cleaned = web_collect.owner_question(self.state, "oc_owner", made)

        pack_long = cleaned["questions"][0]["decision_pack"]
        exp_long = pack_long.get("expanded_background", "")
        self.assertTrue(exp_long)
        for leaked in ("msg:om_abc123XYZ", "c12", "主人"):
            self.assertNotIn(leaked, pack_long["background"])
            self.assertNotIn(leaked, exp_long)
        self.assertIn("请你确认", exp_long)
        self.assertIn("详细对比说明内容", exp_long)

        pack_same = cleaned["questions"][1]["decision_pack"]
        self.assertEqual(pack_same.get("background"), "先核对缓存策略")
        self.assertNotIn("expanded_background", pack_same)

        pack_empty = cleaned["questions"][2]["decision_pack"]
        self.assertEqual(pack_empty.get("background"), "使用联合索引")
        self.assertNotIn("expanded_background", pack_empty)

    def test_p2_1_delegate_refusal_normalizes_indented_lines_before_clipping(self):
        indented_bg = "\n".join(f"{' ' * 20}第 {i:03d} 行日志" for i in range(100)) + "\n" + (" " * 20) + "先部署上线到生产"
        self.assertGreater(len(indented_bg), 3000)
        q_bg = {
            "id": "q-bg",
            "kind": "decision",
            "question": "选哪套排查步骤？",
            "decision_pack": {"background": indented_bg},
            "options": [{"label": "方案 A"}, {"label": "方案 B"}],
        }
        pack = decision_pack.extract(q_bg)
        self.assertIsNotNone(pack)
        self.assertIn("先部署上线到生产", pack.get("expanded_background", ""))
        self.assertIn("部署", ask_kinds.delegate_refusal([q_bg]))

        indented_ev = "\n".join(f"{' ' * 24}样本 {i:02d}" for i in range(20)) + "\n" + (" " * 24) + "会删除线上数据"
        self.assertGreater(len(indented_ev), 400)
        q_ev = {
            "id": "q-ev",
            "kind": "decision",
            "question": "选哪版？",
            "decision_pack": {"evidence": indented_ev},
            "options": [{"label": "A"}, {"label": "B"}],
        }
        self.assertIn("删除", ask_kinds.delegate_refusal([q_ev]))


if __name__ == "__main__":
    unittest.main()
