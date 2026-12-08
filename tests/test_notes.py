"""Behavior unit tests for covey/core/notes.py (local Markdown note storage, optimistic lock, meta cache, escaping)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from covey.core import notes

TOPIC_A = "a" * 32
PROJECT_A = "proj0001"


class NotesStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir(parents=True)
        notes.clear_meta_cache()
        self.addCleanup(notes.clear_meta_cache)

    def test_note_path_validates_scope_and_rejects_traversal(self) -> None:
        self.assertEqual(
            notes.note_path(self.state, "topic", TOPIC_A),
            self.state / "topics" / TOPIC_A / "note.md",
        )
        self.assertEqual(
            notes.note_path(self.state, "project", PROJECT_A),
            self.state / "projects" / PROJECT_A / "note.md",
        )
        for bad_scope, bad_key in (
            ("other", TOPIC_A),
            ("topic", "../escape"),
            ("topic", "short"),
            ("topic", "Z" * 32),
            ("project", "../etc"),
            ("project", "ab"),
        ):
            with self.assertRaises(ValueError, msg=f"{bad_scope}:{bad_key}"):
                notes.note_path(self.state, bad_scope, bad_key)

    def test_frontmatter_roundtrip_is_lossless_and_handles_plain_markdown(self) -> None:
        body = "---\n# 第一节：结论\n\n- 要点 1：保留引文\n- 要点 2：保留末尾换行\n"
        saved, backup = notes.write_note(
            self.state,
            "topic",
            TOPIC_A,
            body,
            base_rev="",
            last_sent_at=1700000100,
            now=1700000200,
        )
        self.assertIsNone(backup)
        self.assertTrue(saved.exists)
        self.assertEqual(saved.rev, notes.content_rev(body))
        self.assertEqual(saved.updated_at, 1700000200)
        self.assertEqual(saved.last_sent_at, 1700000100)

        feishu = notes.NoteFeishuMeta(
            doc_token="doxcn12345678",
            doc_url="https://example.feishu.cn/docx/doxcn12345678",
            doc_type="docx",
            doc_title='标题含 "引号" 和: 冒号',
            last_revision_id=7,
            synced_at=1700000300,
            synced_cursor_line=2,
            last_local_sha256=saved.rev,
        )
        notes.update_feishu_meta(self.state, "topic", TOPIC_A, feishu, now=1700000300)

        reloaded = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertEqual(reloaded.markdown, body)
        self.assertEqual(reloaded.rev, saved.rev)
        self.assertEqual(reloaded.last_sent_at, 1700000100)
        self.assertIsNotNone(reloaded.feishu)
        assert reloaded.feishu is not None
        self.assertEqual(reloaded.feishu.doc_title, '标题含 "引号" 和: 冒号')
        self.assertEqual(reloaded.feishu.last_revision_id, 7)
        self.assertEqual(reloaded.feishu.synced_cursor_line, 2)

        # Plain hand-edited Markdown file without YAML frontmatter still reads cleanly.
        plain_path = notes.note_path(self.state, "project", PROJECT_A)
        plain_path.parent.mkdir(parents=True, exist_ok=True)
        plain_path.write_text("---\n手写内容，不含 frontmatter\n", encoding="utf-8")
        plain = notes.read_note(self.state, "project", PROJECT_A)
        self.assertTrue(plain.exists)
        self.assertEqual(plain.markdown, "---\n手写内容，不含 frontmatter\n")

    def test_optimistic_lock_conflict_and_force_overwrite_creates_bounded_backups(self) -> None:
        first, _ = notes.write_note(self.state, "topic", TOPIC_A, "第一版内容", base_rev="", now=1700000001)
        second, _ = notes.write_note(self.state, "topic", TOPIC_A, "第二版内容", base_rev=first.rev, now=1700000002)

        # Stale base_rev fails without modifying disk.
        with self.assertRaises(notes.NoteConflict) as ctx:
            notes.write_note(self.state, "topic", TOPIC_A, "陈旧覆盖", base_rev=first.rev, now=1700000003)
        self.assertEqual(ctx.exception.current.rev, second.rev)
        self.assertEqual(ctx.exception.current.markdown, "第二版内容")
        self.assertEqual(notes.read_note(self.state, "topic", TOPIC_A).markdown, "第二版内容")

        # force=True writes backup snapshot note.bak.<ts>.md before replacing.
        forced, backup = notes.write_note(
            self.state,
            "topic",
            TOPIC_A,
            "强制覆盖版",
            base_rev=first.rev,
            force=True,
            now=1700000010,
        )
        self.assertEqual(forced.markdown, "强制覆盖版")
        self.assertIsNotNone(backup)
        assert backup is not None
        self.assertTrue(backup.name.startswith("note.bak.1700000010"))
        self.assertIn("第二版内容", backup.read_text(encoding="utf-8"))

        # Ensure backup count stays bounded by BACKUP_KEEP.
        for idx in range(notes.BACKUP_KEEP + 5):
            notes.backup_note(self.state, "topic", TOPIC_A, now=1700000100 + idx)
        backups = list(notes.note_path(self.state, "topic", TOPIC_A).parent.glob("note.bak.*.md"))
        self.assertLessEqual(len(backups), notes.BACKUP_KEEP)

        # Oversized body is rejected cleanly.
        with self.assertRaises(ValueError):
            notes.write_note(self.state, "topic", TOPIC_A, "a" * (notes.MAX_BYTES + 1), force=True)

    def test_note_meta_omits_empty_caches_by_stamp_and_counts_pending_append(self) -> None:
        self.assertIsNone(notes.note_meta(self.state, "topic", TOPIC_A))

        # Empty body without Feishu link is omitted from note_meta.
        notes.write_note(self.state, "topic", TOPIC_A, "   \n", base_rev="", now=1700000001)
        self.assertIsNone(notes.note_meta(self.state, "topic", TOPIC_A))

        # Non-empty body with archive divider counts total and unsent items.
        md = (
            "<!-- anchor: seq=1 sent=true -->\n> 旧摘录\n\n"
            "--- 上次汇总已发给 T1 · 10:00（1 条）---\n\n"
            "- 新问题一\n- 新问题二\n"
        )
        saved, _ = notes.write_note(self.state, "topic", TOPIC_A, md, force=True, now=1700000050)
        meta = notes.note_meta(self.state, "topic", TOPIC_A)
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta["rev"], saved.rev)
        self.assertEqual(meta["item_count"], 3)
        self.assertEqual(meta["unsent_count"], 2)
        self.assertNotIn("feishu", meta)

        # Linking a Feishu doc at line 3 yields pending_append = 2 for the two trailing items.
        notes.update_feishu_meta(
            self.state,
            "topic",
            TOPIC_A,
            notes.NoteFeishuMeta(
                doc_token="doxcn99998888",
                doc_url="https://example.feishu.cn/docx/doxcn99998888",
                doc_type="wiki",
                doc_title="精读笔记",
                last_revision_id=4,
                synced_at=1700000060,
                synced_cursor_line=4,
            ),
            now=1700000060,
        )
        meta2 = notes.note_meta(self.state, "topic", TOPIC_A)
        assert meta2 is not None
        self.assertEqual(meta2["feishu"]["doc_type"], "wiki")
        self.assertEqual(meta2["feishu"]["pending_append"], 2)

        # Mutating returned dict does not poison the cache.
        meta2["item_count"] = 999
        self.assertEqual(notes.note_meta(self.state, "topic", TOPIC_A)["item_count"], 3)

    def test_extract_unsent_delta_advances_cursor(self) -> None:
        md = "第一行\n第二行\n第三行\n第四行"
        full_delta, cur = notes.extract_unsent_delta(md, 0)
        self.assertEqual(full_delta, md)
        self.assertEqual(cur, 4)

        tail, cur2 = notes.extract_unsent_delta(md, 2)
        self.assertEqual(tail, "第三行\n第四行")
        self.assertEqual(cur2, 4)

        empty, cur3 = notes.extract_unsent_delta(md, 4)
        self.assertEqual(empty, "")
        self.assertEqual(cur3, 4)

    def test_escape_feishu_markdown_protects_code_blocks_and_inline_code(self) -> None:
        raw = (
            "正文里有 <topic_id> 和 </tag> 还有 <div class=\"x\">，以及已有 \\<kept>。\n"
            "比较表达式 a < b and c > d 不动，链接 <https://example.feishu.cn/docx/abc12345> 也不动。\n"
            "<!-- anchor: seq=3 sent=false -->\n"
            "行内代码 `<raw_tag>` 与双反引号 ``<keep_me>`` 保持原样，但后面 <outside> 要转义。\n"
            "```xml\n"
            "<callout><topic_id>inside fence</topic_id></callout>\n"
            "```\n"
            "~~~html\n"
            "<section>tilde fence</section>\n"
            "~~~\n"
            "围栏外的 <after_fence> 需要转义。\n"
        )
        escaped = notes.escape_feishu_markdown(raw)
        self.assertIn("\\<topic_id>", escaped)
        self.assertIn("\\</tag>", escaped)
        self.assertIn('\\<div class="x">', escaped)
        self.assertIn("\\<kept>", escaped)
        self.assertNotIn("\\\\<kept>", escaped)
        self.assertIn("a < b and c > d", escaped)
        self.assertIn("<https://example.feishu.cn/docx/abc12345>", escaped)
        self.assertIn("<!-- anchor: seq=3 sent=false -->", escaped)
        self.assertIn("`<raw_tag>`", escaped)
        self.assertIn("``<keep_me>``", escaped)
        self.assertIn("\\<outside>", escaped)
        self.assertIn("<callout><topic_id>inside fence</topic_id></callout>", escaped)
        self.assertIn("<section>tilde fence</section>", escaped)
        self.assertIn("\\<after_fence>", escaped)


if __name__ == "__main__":
    unittest.main()
