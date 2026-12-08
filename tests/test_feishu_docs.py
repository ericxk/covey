"""Mocked behavior unit tests for covey/feishu/docs.py (lark-cli --as user wrapper).

All subprocess invocations are mocked; zero real Feishu network requests are made and all sample URLs
use example.feishu.cn.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.feishu import docs

ALL_SCOPES = "docx:document:create docx:document:readonly docx:document:write_only drive:drive:readonly"


def _proc(payload: dict, rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["lark-cli"],
        returncode=rc,
        stdout=json.dumps(payload, ensure_ascii=False),
        stderr="",
    )


class FeishuDocsProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        docs.clear_probe_cache()
        self.addCleanup(docs.clear_probe_cache)

    def test_probe_order_proxy_then_default_then_bridge_and_ttl_cache(self) -> None:
        seen_argvs: list[list[str]] = []

        def fake_run(argv, **kwargs):
            seen_argvs.append(list(argv))
            if "--profile" in argv and argv[argv.index("--profile") + 1] == "proxy-prof":
                return _proc({"appId": "cli_proxy", "identities": {"user": {"status": "expired"}}})
            if "--profile" not in argv:
                return _proc({
                    "appId": "cli_default",
                    "identities": {"user": {"status": "ready", "openId": "ou_other_app", "scope": ALL_SCOPES}},
                })
            raise AssertionError(f"should stop at default profile before bridge: {argv}")

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            res = docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=100.0,
            )
            # Second call inside 60s TTL hits cache without spawning lark-cli again.
            res2 = docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=130.0,
            )
            # Call past 60s TTL probes again.
            docs.probe_user_docs_profile(
                env={"COVEY_PROXY_PROFILE": "proxy-prof", "HOME": "/nonexistent"},
                bridge_profile="bridge-prof",
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                now=165.0,
            )

        self.assertTrue(res.ready)
        self.assertEqual(res.profile, "")
        self.assertEqual(res.app_id, "cli_default")
        self.assertEqual(res, res2)
        # 2 probes on first miss (proxy-prof, default) + 0 on cache hit + 2 after TTL expiry = 4 calls.
        self.assertEqual(len(seen_argvs), 4)
        self.assertEqual(seen_argvs[0], ["lark-cli", "--profile", "proxy-prof", "auth", "status", "--json"])
        self.assertEqual(seen_argvs[1], ["lark-cli", "auth", "status", "--json"])

    def test_probe_rejects_same_app_open_id_mismatch_and_missing_scopes(self) -> None:
        # Same appId with different openId must be refused.
        def same_app_other_user(argv, **kwargs):
            return _proc({
                "appId": "cli_bot",
                "identities": {"user": {"status": "ready", "openId": "ou_stranger", "scope": ALL_SCOPES}},
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=same_app_other_user):
            res = docs.probe_user_docs_profile(
                env={"HOME": "/nonexistent"},
                bot_app_id="cli_bot",
                owner_open_id="ou_owner",
                force=True,
            )
        self.assertFalse(res.ready)
        self.assertEqual(res.hint, docs.FEISHU_LOGIN_HINT)
        self.assertIn("不一致", res.reason)

        # Missing write scope returns ready=False with clear hint.
        def missing_scope(argv, **kwargs):
            return _proc({
                "appId": "cli_user",
                "identities": {"user": {"status": "ready", "openId": "ou_x", "scope": "docx:document:readonly"}},
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=missing_scope):
            res2 = docs.probe_user_docs_profile(env={"HOME": "/nonexistent"}, force=True)
        self.assertFalse(res2.ready)
        self.assertIn("docx:document:create", res2.reason)
        self.assertEqual(res2.hint, docs.FEISHU_LOGIN_HINT)

    def test_probe_falls_back_to_real_user_home_for_lark_cli_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real_home = Path(tmp) / "real-user"
            (real_home / ".lark-cli").mkdir(parents=True)
            fake_home = Path(tmp) / "isolated-home"
            fake_home.mkdir()
            captured_envs: list[dict] = []

            def fake_run(argv, **kwargs):
                captured_envs.append(dict(kwargs.get("env") or {}))
                return _proc({"appId": "cli_u", "identities": {"user": {"status": "ready", "scope": ALL_SCOPES}}})

            with mock.patch("covey.feishu.docs.pwd.getpwuid", return_value=SimpleNamespace(pw_dir=str(real_home))), \
                    mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
                res = docs.probe_user_docs_profile(env={"HOME": str(fake_home)}, force=True)

            self.assertTrue(res.ready)
            self.assertEqual(captured_envs[0]["HOME"], str(real_home))


class FeishuDocsOperationsTest(unittest.TestCase):
    def test_create_doc_uses_stdin_escapes_tags_and_prepends_source_link(self) -> None:
        captured: dict = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["input"] = kwargs.get("input")
            return _proc({
                "code": 0,
                "data": {
                    "document_id": "doxcnCreate001",
                    "url": "https://example.feishu.cn/docx/doxcnCreate001",
                    "title": "精读笔记",
                    "revision_id": 1,
                },
            })

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            res = docs.create_doc(
                "user-prof",
                "精读笔记",
                "检查 <topic_id> 与 `<keep>` 差异",
                source_title="T12 缓存排查",
                source_url="https://example.feishu.cn/topics/" + "a" * 32,
            )

        self.assertEqual(res["token"], "doxcnCreate001")
        self.assertEqual(res["url"], "https://example.feishu.cn/docx/doxcnCreate001")
        self.assertEqual(res["revision_id"], 1)
        self.assertEqual(res["mode"], "user")
        self.assertIn("--content", captured["argv"])
        self.assertEqual(captured["argv"][captured["argv"].index("--content") + 1], "-")
        self.assertIn("--parent-position", captured["argv"])
        self.assertIn("my_library", captured["argv"])
        self.assertIn("T12 缓存排查", captured["input"])
        self.assertIn("[在 Covey 工作台打开](https://example.feishu.cn/topics/", captured["input"])
        self.assertIn("\\<topic_id>", captured["input"])
        self.assertIn("`<keep>`", captured["input"])

    def test_inspect_doc_unwraps_wiki_and_verifies_outline_and_rejects_non_docx(self) -> None:
        calls: list[list[str]] = []

        def fake_wiki(argv, **kwargs):
            calls.append(list(argv))
            if "+inspect" in argv:
                return _proc({"data": {"obj_type": "docx", "obj_token": "doxcnWikiDoc01", "title": "旧名"}})
            if "+fetch" in argv:
                return _proc({"data": {"document": {"title": "知识库精读文档", "revision_id": 15}}})
            raise AssertionError(f"unexpected call: {argv}")

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_wiki):
            info = docs.inspect_doc("", "https://example.feishu.cn/wiki/wikcnAbcDef12345")

        self.assertEqual(info["token"], "doxcnWikiDoc01")
        self.assertEqual(info["doc_type"], "wiki")
        self.assertEqual(info["title"], "知识库精读文档")
        self.assertEqual(info["revision_id"], 15)
        self.assertIn("--scope", calls[1])
        self.assertIn("outline", calls[1])

        # Non-docx (sheet) is refused cleanly.
        with mock.patch(
            "covey.feishu.docs.subprocess.run",
            return_value=_proc({"data": {"obj_type": "sheet", "obj_token": "shtcn123"}}),
        ):
            with self.assertRaises(docs.DocsError):
                docs.inspect_doc("", "https://example.feishu.cn/wiki/wikcnSheet12345")

        # Invalid URL rejected before any CLI call.
        with self.assertRaises(ValueError):
            docs.inspect_doc("", "http://example.feishu.cn/sheets/abc1234567")

    def test_append_and_overwrite_doc_pass_revision_and_stdin(self) -> None:
        seen: list[tuple[list[str], str | None]] = []

        def fake_run(argv, **kwargs):
            seen.append((list(argv), kwargs.get("input")))
            return _proc({"data": {"revision_id": 19}})

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=fake_run):
            a_res = docs.append_doc("", "doxcnTok01", "新增 <tag> 段落", revision_id=18)
            o_res = docs.overwrite_doc("", "doxcnTok01", "全文 <tag> 覆盖", revision_id=19)

        self.assertEqual(a_res["revision_id"], 19)
        self.assertEqual(o_res["revision_id"], 19)
        self.assertIn("append", seen[0][0])
        self.assertIn("18", seen[0][0])
        self.assertIn("\\<tag>", seen[0][1] or "")
        self.assertIn("overwrite", seen[1][0])
        self.assertIn("19", seen[1][0])
        self.assertIn("\\<tag>", seen[1][1] or "")

    def test_check_overwrite_safety_detects_comments_rich_blocks_and_rev_drift(self) -> None:
        # Case 1: unresolved comments + rich blocks (while <callout> inside <codeblock> is ignored).
        def rich_and_comments(argv, **kwargs):
            if "+fetch" in argv:
                xml = (
                    "<document><paragraph>正文</paragraph>"
                    "<codeblock><callout>code sample</callout></codeblock>"
                    "<whiteboard id='w1'/><bitable id='b1'/><image token='img1'/>"
                    "</document>"
                )
                return _proc({"data": {"revision_id": 22, "content": xml, "reference_map": {"comments": {"c1": {}}}}})
            if "+list-comments" in argv:
                return _proc({"data": {"items": [{"comment_id": "c1"}, {"comment_id": "c2"}]}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rich_and_comments):
            safety = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=22)

        self.assertFalse(safety.safe)
        self.assertEqual(safety.conflict_kind, "feishu_has_comments_or_rich")
        self.assertEqual(safety.comment_count, 2)
        self.assertEqual(safety.rich_blocks, ("bitable", "image", "whiteboard"))
        self.assertNotIn("callout", safety.rich_blocks)

        # Case 2: clean doc, but remote revision_id changed.
        def rev_changed(argv, **kwargs):
            if "+fetch" in argv:
                return _proc({"data": {"revision_id": 25, "content": "<document><paragraph>ok</paragraph></document>"}})
            if "+list-comments" in argv:
                return _proc({"data": {"items": []}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rev_changed):
            safety2 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=22)

        self.assertFalse(safety2.safe)
        self.assertEqual(safety2.conflict_kind, "feishu_rev_changed")
        self.assertEqual(safety2.revision_id, 25)

        # Case 3: clean doc and matching revision_id -> safe!
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=rev_changed):
            safety3 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=25)

        self.assertTrue(safety3.safe)
        self.assertEqual(safety3.conflict_kind, "")
        self.assertIn("<paragraph>ok</paragraph>", safety3.remote_content)

        # Case 4: reference_map nested under data.document is detected even when list-comments returns empty.
        def nested_ref_comments(argv, **kwargs):
            if "+fetch" in argv:
                return _proc({
                    "data": {
                        "document": {
                            "revision_id": 25,
                            "content": "<document><paragraph>正文</paragraph></document>",
                            "reference_map": {"comments": {"c1": {"data": "评论内容"}}},
                        }
                    }
                })
            if "+list-comments" in argv:
                return _proc({"data": {"items": []}})
            raise AssertionError(argv)

        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=nested_ref_comments):
            safety4 = docs.check_overwrite_safety("", "doxcnSafe01", expected_revision_id=25)
        self.assertFalse(safety4.safe)
        self.assertEqual(safety4.comment_count, 1)
        self.assertEqual(safety4.conflict_kind, "feishu_has_comments_or_rich")
        self.assertIn("正文", safety4.remote_content)

    def test_mutating_timeout_marks_uncertain_and_parse_doc_url_rejects_line_separators(self) -> None:
        with mock.patch("covey.feishu.docs.subprocess.run", side_effect=subprocess.TimeoutExpired(["lark-cli"], 90)):
            with self.assertRaises(docs.DocsError) as ctx:
                docs.append_doc("", "doxcnTok01", "- 新内容")
        self.assertTrue(ctx.exception.uncertain)
        self.assertIn("不确定", str(ctx.exception))
        self.assertNotIn("稍后重试", str(ctx.exception))

        for bad_url in (
            "https://example.feishu.cn/docx/doxcn12345678#x\u0085y",
            "https://example.feishu.cn/docx/doxcn12345678?a=\u2028b",
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    docs.parse_doc_url(bad_url)


if __name__ == "__main__":
    unittest.main()
