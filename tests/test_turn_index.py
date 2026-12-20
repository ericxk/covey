"""老对话全文索引 (core/turn_index.py): where it goes (the lock directory, a local state directory, none on a network disk),
its generations (a build killed half way, a leftover -wal, another schema), what the journal brings and what a reconcile
finds when the journal cannot say (gone, cut, replaced, RELIST, written while the Bridge was away), and what a search finds,
on records written into a temporary state directory."""
from __future__ import annotations

import errno
import gc
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from support.records import state_dir, write_job
from covey.core import file_lock, job_archive, procfs, store, turn_index
from covey.core.jobs import job_file, read_job_record

CHAT = "oc_dm"
OTHER = "oc_other"
# A checkpoint with the shapes the Bridge's state directories have (fake values): a dict (topic_gist, revisit), lists of dicts
# with lists in them (questions), a list of strings and dicts (external_tasks), the answers the Bridge keeps (dicts in dicts),
# flags, nulls and empty ones.
CHECKPOINT = {
    "phase": "改代码",
    "topic_gist": {"essence": "修网页搜索摘录", "goal": "摘录里不见花括号", "involves": "core/turn_index.py", "related": ["T12", "T34"],
                   "changed": "第一次"},
    "questions": [{"id": "deploy_now", "header": "部署", "question": "现在部署吗？", "multiple": True,
                   "options": [{"label": "部署（推荐）", "description": "改动马上生效"}, {"label": "先不部署", "description": "等合批"}]}],
    "external_tasks": ["covey bg list", {"id": "trial-404", "query": "https://example.com/runs/QueryToken0000AAAA", "pid": 4242,
                                         "done": False, "note": None}],
    "revisit": {"minutes": 30, "look": "看构建", "check": {"run": ["test", "-e", "/absolute/run/done"], "every": 5}},
    "saved_user_answers": {"questions": [{"id": "answer", "header": "补充信息", "question": "要不要部署？"}],
                           "answers": {"answer": {"answers": ["部署", "https://example.feishu.cn/wiki/WikiTokenForTheTest0000"]}},
                           "delivery": "unconfirmed"},
    "requires_user": False,
    "unchanged": True,
    "next_step": None,
    "steps": [],
    "acceptance": {},
    "criteria": [{"item": "", "state": None}],
    "bridge_preflight": {"artifacts": ["/absolute/not/searched"]},
    "origin": "project_ask",
}


def plain_env():
    """This process's environment without COVEY_LOCK_ROOT: the index goes in the state directory."""
    return mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key != file_lock.LOCK_ROOT_ENV},
                           clear=True)


class Case(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        env = plain_env()
        env.start()
        self.addCleanup(env.stop)
        local = mock.patch.object(procfs, "filesystem", return_value="ext4")
        local.start()
        self.addCleanup(local.stop)
        self.folder = self.state / turn_index.DIR
        self.folder.mkdir()
        self.number = 0

    def turn(self, words, *, status="done", chat=CHAT, topic="a1" * 16, checkpoint=None, key=None):
        self.number += 1
        key = key or f"k{self.number}"
        fields = {"chat_id": chat, "topic_id": topic, "job_id": self.number, "status": status, "user_text": f"第 {self.number} 轮",
                  "final_text": words, "sender_id": "ou_owner", "workspace_name": "DataLab"}
        if checkpoint is not None:
            path = self.state / "checkpoints" / f"{key}.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
            fields["checkpoint_path"] = str(path)
        write_job(self.state, key, **fields)
        store.flush_notes()
        return key

    def archive(self, key):
        path = job_file(self.state, key)
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)),
                                                lambda current: True))
        store.flush_notes()

    def built(self):
        """A generation built from the records now, named by the pointer."""
        target = turn_index.next_generation(self.folder)
        counts = turn_index.build(self.state, target)
        turn_index._point(self.folder, target, counts)
        return target

    def found(self, *needles, chats=(CHAT,), skip=frozenset()):
        result = turn_index.older(self.state, needles, chats, skip)
        self.assertEqual(result.missing, "")
        return sorted(record["job_id"] for record, _ in result.turns)

    def index(self):
        index, why = turn_index._open(turn_index.current(self.folder))
        self.assertEqual(why, "")
        self.addCleanup(index.close)
        return index


class PlaceTest(unittest.TestCase):
    """The three places: in COVEY_LOCK_ROOT, in a state directory on a local disk, none on a network disk."""

    def test_schema_is_v4_for_engineering_fields(self):
        self.assertEqual(turn_index.SCHEMA, 4)

    def test_in_the_lock_directory_when_it_is_set(self):
        state = state_dir(self)
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent) / "locks"
            with mock.patch.dict(os.environ, {file_lock.LOCK_ROOT_ENV: str(root)}), \
                    mock.patch.object(procfs, "filesystem", return_value="nfs4"):
                folder, where = turn_index.place(state)
                self.assertEqual((folder.parent, where), (root, turn_index.LOCK_ROOT))
                self.assertRegex(folder.name, r"^turn-index-[0-9a-f]{24}$")
                turn_index.Keeper._make(folder, where)
                self.assertEqual(oct(folder.stat().st_mode & 0o777), "0o700")
                # The same for doctor, from the service's manifest rather than its own environment.
            self.assertEqual(turn_index.place(state, {file_lock.LOCK_ROOT_ENV: str(root)})[0], folder)

    def test_in_the_state_directory_on_a_local_disk(self):
        state = state_dir(self)
        with plain_env(), mock.patch.object(procfs, "filesystem", return_value="ext4"):
            self.assertEqual(turn_index.place(state), (state / "turn-index", turn_index.LOCAL))
        with plain_env(), mock.patch.object(procfs, "filesystem", return_value=None):  # Unknown (a Mac): local.
            self.assertEqual(turn_index.place(state), (state / "turn-index", turn_index.LOCAL))

    def test_none_on_a_network_disk_and_the_keeper_says_why(self):
        from covey.core import local_paths
        state = state_dir(self)
        logs, shutdown = [], threading.Event()
        shutdown.set()
        with plain_env(), mock.patch.object(procfs, "filesystem", return_value="nfs4"):
            folder_cached, where_cached = turn_index.place(state)
            self.assertEqual(where_cached, turn_index.LOCAL_CACHE)
            self.assertEqual(folder_cached, local_paths.state_cache_dir(state, turn_index.DIR, probe_write=False))
        with plain_env(), mock.patch.object(procfs, "filesystem", return_value="nfs4"), \
                mock.patch.object(local_paths, "state_cache_dir", side_effect=OSError("no local cache")):
            folder, why = turn_index.place(state)
            self.assertIsNone(folder)
            self.assertIn("网络盘（nfs4）", why)
            turn_index.Keeper(state, logs.append).run(shutdown)
            self.assertEqual(turn_index.older(state, ["任何词"], [CHAT]).missing, why)
        self.assertEqual(logs, [f"turn index none: {why}"])
        self.assertFalse((state / "turn-index").exists())

    def test_network_file_systems(self):
        self.assertTrue(all(procfs.network(kind) for kind in ("nfs", "nfs4", "cifs", "fuse.sshfs")))
        self.assertFalse(any(procfs.network(kind) for kind in ("ext4", "xfs", "tmpfs", "overlay", "apfs")))

    def test_no_index_without_trigram_search(self):
        state = state_dir(self)
        logs, shutdown = [], threading.Event()
        shutdown.set()
        with plain_env(), mock.patch.object(procfs, "filesystem", return_value="ext4"), \
                mock.patch.object(turn_index, "missing_fts", return_value="没有 trigram"):
            turn_index.Keeper(state, logs.append).run(shutdown)
        self.assertEqual(logs, ["turn index none: 没有 trigram"])
        self.assertEqual(turn_index.status(state), "没有 trigram")
        self.assertEqual(turn_index.missing_fts(), "")  # This Python's SQLite has it.


class DoctorTest(Case):
    """doctor's row: why there is none, still to be built, or where and how big; files only, never degraded."""

    def test_none_then_to_be_built_then_where_and_how_big(self):
        from covey.core import local_paths
        from covey.service import doctor, doctor_words
        manifest = {"state_dir": str(self.state), "environment": {}}
        with mock.patch.object(procfs, "filesystem", return_value="nfs4"):
            local_cached = doctor.turn_index_row(manifest)
        self.assertEqual(local_cached["where"], turn_index.LOCAL_CACHE)
        self.assertEqual(doctor_words.turn_index_rows(local_cached)[0][0], doctor_words.INFO)
        with mock.patch.object(procfs, "filesystem", return_value="nfs4"), \
                mock.patch.object(local_paths, "state_cache_dir", side_effect=OSError("no local cache")):
            none = doctor.turn_index_row(manifest)
        why = "状态目录在网络盘（nfs4）上，本机缓存目录也不可用（no local cache）"
        self.assertEqual(none, {"where": "none", "why": why})
        self.assertEqual(doctor_words.turn_index_rows(none)[0][:2],
                         (doctor_words.NOTE, f"老对话全文索引没建：{why}；管家按线索找话题只搜近期的轮次"))
        waiting = doctor.turn_index_row(manifest)
        self.assertEqual(waiting, {"where": turn_index.LOCAL, "folder": str(self.folder)})
        self.assertEqual(doctor_words.turn_index_rows(waiting),
                         [(doctor_words.INFO, "老对话全文索引还没建好：状态目录里（本地盘），Bridge 启动两分钟后在后台建", "")])
        self.turn("对过账的一轮")
        made = self.built()
        found = doctor.turn_index_row(manifest)
        self.assertEqual((found["file"], found["turns"], found["indexed"]), (made.name, 1, 1))
        self.assertGreater(found["bytes"], 0)
        (line,) = doctor_words.turn_index_rows(found)
        self.assertEqual(line[0], doctor_words.INFO)
        self.assertRegex(line[1], r"^老对话全文索引在状态目录里（本地盘）：1 轮，\d+ MB，.+ 建好$")
        self.assertEqual(doctor_words.turn_index_rows({}), [])


class SearchTest(Case):
    def test_archived_and_hot_turns_by_trigrams_short_words_and_case(self):
        first = self.turn("把 Revive_Topic 删掉了，写进 /absolute/run/REPORT.md")
        second = self.turn("归档话题能取回", checkpoint={"artifacts": ["/absolute/data/图.png"], "bridge_preflight": "不搜"})
        self.turn("别的群里也有 revive_topic", chat=OTHER)
        running = self.turn("还在跑 revive_topic", status="running")
        self.archive(first)
        self.archive(second)
        self.built()
        self.assertEqual(self.found("revive_topic"), [1])  # Not #4: a running job has no words in the index yet.
        self.assertEqual(self.found("revive_topic", chats=(CHAT, OTHER)), [1, 3])
        self.assertEqual(self.found("归档"), [2])  # Two characters: looked for in the kept words.
        self.assertEqual(self.found("取"), [2])
        self.assertEqual(self.found("图.png"), [2])  # In the checkpoint.
        self.assertEqual(self.found("不搜"), [])  # The Bridge's own checkpoint field.
        self.assertEqual(self.found("REVIVE"), [1])  # Folded.
        self.assertEqual(self.found("run/report.md"), [1])
        self.assertEqual(self.found("没有这个词"), [])
        # Those the caller has from jobs/ are left out (by file name) before their words are unpacked.
        self.assertEqual(self.found("revive_topic", "归档", skip={job_file(self.state, first).name}), [2])
        record, words = turn_index.older(self.state, ["能取回"], [CHAT]).turns[0]
        self.assertEqual(record, {key: value for key, value in read_job_record(job_file(self.state, second)).items()
                                  if key in turn_index.RECORD})
        self.assertEqual(words, [("结果", "归档话题能取回", True), ("检查点产物", "/absolute/data/图.png", True),
                                 ("用户的话", "第 2 轮", False), ("仓库", "DataLab", True)])
        self.assertEqual(self.index().counts(), (4, 3))
        self.assertEqual(running, "k4")

    def test_the_turns_skipped_are_not_read_and_the_rest_come_a_chunk_at_a_time(self):
        keys = [self.turn(f"第 {number} 次部署") for number in range(1, 6)]
        self.built()
        skip = {job_file(self.state, key).name for key in keys[:3]}  # What the caller read in jobs/.
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn
        with mock.patch.object(turn_index, "CHUNK", 1), mock.patch.object(turn_index.sqlite3, "connect", traced), \
                mock.patch.object(turn_index.zlib, "decompress", wraps=zlib.decompress) as unpacked:
            self.assertEqual(self.found("部署", skip=skip), [4, 5])  # Two characters: every turn's words looked at...
            # ...but only those of the two not skipped are read, one chunk (here one row) a statement, and unpacked.
            self.assertEqual([("rid IN" in sql) for sql in statements if "data" in sql], [True, True])
            self.assertEqual(unpacked.call_count, 2)
            self.assertEqual(self.found("次部署", "部署", skip=skip), [4, 5])
            self.assertEqual(self.found("部署"), [1, 2, 3, 4, 5])

    def test_a_needle_of_many_trigrams_and_quotes(self):
        long = "一段很长的结论" * 20 + '带 "引号" 的'
        self.turn(long)
        self.built()
        self.assertEqual(self.found(long), [1])
        self.assertEqual(self.found('"引号"'), [1])
        self.assertEqual(self.found(long + "!"), [])  # A trigram it has not.

    def test_final_sigma_folds_both_ways(self):
        self.turn("ΟΔΟΣ μας")
        self.built()
        self.assertEqual(self.found("ΟΔΟΣ"), [1])
        self.assertEqual(self.found("οδος"), [1])
        self.assertEqual(self.found("οδοσ"), [1])

    def test_without_a_generation_it_says_so(self):
        self.turn("x")
        self.assertEqual(turn_index.older(self.state, ["xyz"], [CHAT]).missing, "本机的老对话全文索引还没建好")
        turn_index._status[str(self.state)] = "还在建"
        self.addCleanup(turn_index._status.clear)
        self.assertEqual(turn_index.older(self.state, ["xyz"], [CHAT]).missing, "还在建")

    def test_a_checkpoint_s_dicts_are_kept_as_their_values(self):
        first = self.turn("改好了", checkpoint=CHECKPOINT)
        self.archive(first)
        self.built()
        self.assertEqual(self.found("摘录里不见花括号"), [1])
        self.assertEqual(self.found("querytoken0000aaaa"), [1])  # A token in a dict in a list.
        self.assertEqual(self.found("/absolute/run/done"), [1])  # A path in a list in a dict.
        self.assertEqual(self.found("WikiToken"), [1])  # The owner's answer, two dicts down.
        self.assertEqual(self.found("deploy_now · 部署"), [1])
        for key in ("essence", "options", "true", "false", "'", "{"):  # Keys, flags and Python's dict literal: in no turn.
            self.assertEqual(self.found(key), [], key)
        [(_, words)] = turn_index.older(self.state, ["改好了"], [CHAT]).turns
        self.assertEqual(words, [tuple(item) for item in turn_index.words(
            {"final_text": "改好了", "user_text": "第 1 轮", "workspace_name": "DataLab"},
            CHECKPOINT,
        )])

    def test_engineering_fields_and_budgeted_short_scan(self):
        for n in range(1, 5):
            key = f"k-eng-{n}"
            write_job(
                self.state,
                key,
                chat_id=CHAT,
                topic_id="t-eng",
                job_id=n,
                status="done",
                user_text=f"排查锁问题 第{n}次",
                final_text=f"完成第 {n} 轮",
                workspace_name="covey-core",
                result_file_path=f"/abs/run/report_{n}.md",
                delivery={"commit": f"abc123{n}999", "deployed": "deployed"},
            )
        self.built()
        self.assertEqual(self.found("covey-core"), [1, 2, 3, 4])
        self.assertEqual(self.found("report_3.md"), [3])
        self.assertEqual(self.found("abc1232999"), [2])
        # Budgeted short scan inspects newest rows first and sets truncated=True when capped.
        limited = turn_index.older(self.state, ["锁"], [CHAT], max_rows=2)
        self.assertTrue(limited.truncated)
        self.assertEqual([rec["job_id"] for rec, _ in limited.turns], [4, 3])


class WordsTest(unittest.TestCase):
    """What a turn's checkpoint gives topics_search, the 搜更早的对话 page and the index (``words``): each field's values in
    their order, a list's items one by one, no key, brace, quote, flag or null."""

    def test_the_values_of_dicts_and_lists_without_their_keys(self):
        found = turn_index.words({"final_text": "改好了", "status_message": "", "user_text": "修一下"}, CHECKPOINT)
        self.assertEqual(found, [
            ("结果", "改好了", True),
            ("检查点阶段", "改代码", True),
            ("检查点话题要点", "修网页搜索摘录 · 摘录里不见花括号 · core/turn_index.py · T12 · T34 · 第一次", True),
            ("检查点问题", "deploy_now · 部署 · 现在部署吗？ · 部署（推荐） · 改动马上生效 · 先不部署 · 等合批", True),
            ("检查点外部任务", "covey bg list", True),
            ("检查点外部任务", "trial-404 · https://example.com/runs/QueryToken0000AAAA · 4242", True),
            ("检查点到点回来看", "30 · 看构建 · test · -e · /absolute/run/done · 5", True),
            ("检查点用户的回答", "answer · 补充信息 · 要不要部署？ · 部署 · https://example.feishu.cn/wiki/WikiTokenForTheTest0000 · "
                          "unconfirmed", False),
            ("用户的话", "修一下", False),
        ])

    def test_plain(self):
        self.assertEqual(turn_index.plain("  原样 {'a': 1}  "), "  原样 {'a': 1}  ")  # A string the turn wrote is its own.
        self.assertEqual([turn_index.plain(value) for value in (0, 2.5, True, False, None, [], {}, [[None], {"a": ""}])],
                         ["0", "2.5", "", "", "", "", "", ""])
        self.assertEqual(turn_index.plain({"a": [1, {"b": ["深", {"c": "处"}]}], "d": "尾"}), "1 · 深 · 处 · 尾")
        self.assertEqual(turn_index.plain(["markdown", " ", "\n", " column "]), "markdown ·  column ")  # Blank ones left out.

    def test_nesting_deeper_than_the_recursion_limit(self):
        # As a checkpoint file parses: json.loads takes this deep, about three times Python's recursion limit.
        for opening, closing in (('{"a": ', "}"), ("[", "]")):
            deep = json.loads(opening * 3000 + '"底"' + closing * 3000)
            self.assertEqual(turn_index.plain(deep), "底")
            self.assertEqual(turn_index.plain([deep, {"b": deep}, "尾"]), "底 · 底 · 尾")
            self.assertEqual(turn_index.words({"user_text": "问"}, {"phase": deep}),
                             [("检查点阶段", "底", True), ("用户的话", "问", False)])


class LoneSurrogateTest(Case):
    """Half an emoji in a checkpoint (``\\ud83d`` alone in the JSON: no UTF-8 writer takes it, SQLite neither) and a file name
    that is not UTF-8 stay one turn's matter: a build and the journal's cursor go past them."""

    def broken(self, words):
        key = self.turn(words, checkpoint={})
        (self.state / "checkpoints" / f"{key}.json").write_text('{"phase": "表情\\ud83d断了", "completed": ["断在\\udc00这里"]}',
                                                                encoding="utf-8")
        return key

    def test_a_build_keeps_it_with_a_question_mark(self):
        self.broken("半个表情的那轮")
        self.turn("后面一轮")
        self.built()
        self.assertEqual(self.index().counts(), (2, 2))
        self.assertEqual(self.found("断了"), [1])
        self.assertEqual(self.found("后面一轮"), [2])
        _, words = turn_index.older(self.state, ["断了"], [CHAT]).turns[0]
        self.assertEqual(words[1:3], [("检查点阶段", "表情?断了", True), ("检查点做完的步骤", "断在?这里", True)])

    def test_the_journal_goes_past_it(self):
        self.turn("建库时就有的")
        self.built()
        index = self.index()
        self.broken("建库后来的半个表情")
        self.turn("坏的那轮之后")
        self.assertEqual(index.follow(self.state), 2)
        self.assertEqual(index.meta("cursor"), turn_index.position(self.state))
        self.assertEqual(self.found("断了"), [2])
        self.assertEqual(self.found("之后"), [3])

    def test_a_file_name_that_is_not_utf8_is_no_row(self):
        self.turn("一轮")
        (self.state / "jobs" / os.fsdecode(b"\xff.json")).write_text("{}", encoding="utf-8")
        self.built()
        self.assertEqual(self.index().counts(), (1, 1))


class FollowTest(Case):
    def test_the_journal_brings_new_turns_and_an_ended_one_gets_its_words(self):
        self.turn("旧的结论")
        self.built()
        index = self.index()
        key = self.turn("还在跑", status="running")
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("还在跑"), [])
        write_job(self.state, key, status="done", final_text="跑完了：新的结论")
        store.flush_notes()
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("新的结论"), [2])
        self.assertEqual(index.follow(self.state), 0)  # Nothing noted since.

    def test_words_go_into_the_index_again_only_when_they_changed(self):
        key = self.turn("一样的结论")
        self.built()
        index = self.index()
        said = []
        index.conn.set_trace_callback(said.append)
        write_job(self.state, key, card_sequence=7)  # Written again, its words the same.
        store.flush_notes()
        self.assertEqual(index.follow(self.state), 1)
        self.assertFalse([line for line in said if "INTO words" in line])
        write_job(self.state, key, final_text="改过的结论")
        store.flush_notes()
        index.follow(self.state)
        self.assertEqual(len([line for line in said if "INTO words" in line]), 2)  # The old words out, the new in.
        self.assertEqual(self.found("一样的结论"), [])
        self.assertEqual(self.found("改过的结论"), [1])

    def test_a_move_into_the_archive_is_not_read_again(self):
        key = self.turn("要归档的结论")
        self.built()
        index = self.index()
        self.archive(key)
        with mock.patch.object(turn_index, "_made", side_effect=AssertionError("read")):
            self.assertEqual(index.follow(self.state), 1)
        month = job_archive.month_of(read_job_record(job_file(self.state, key)))
        self.assertEqual(index._known()[f"{key}.json"].place, month)
        self.assertEqual(self.found("要归档的结论"), [1])

    def test_a_record_removed_leaves_the_index(self):
        key = self.turn("会被删的结论")
        self.built()
        index = self.index()
        job_file(self.state, key).unlink()
        store.note_change(self.state / "jobs", f"{key}.json")
        store.flush_notes()
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("会被删的结论"), [])
        self.assertEqual(index.counts(), (0, 0))

    def test_the_cursor_is_committed_with_the_rows(self):
        self.built()
        index = self.index()
        before = index.meta("cursor")
        self.turn("一轮")
        with mock.patch.object(turn_index.Index, "_put", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                index.follow(self.state)
        self.assertEqual(index.meta("cursor"), before)  # Rolled back with the row: the name is read again.
        self.assertEqual(index.follow(self.state), 1)
        self.assertNotEqual(index.meta("cursor"), before)
        self.assertEqual(self.found("一轮"), [1])


class RetryTest(Case):
    """A record or checkpoint that is there but the disk fails to read now is no turn without words: it is read again, by the
    next follow and by a reconcile; and a checkpoint written after its turn ended is read by a reconcile."""

    def failing(self, path, times=1):
        """``path`` opened (a checkpoint) or read (a record) ``times`` times with the disk's passing error (EIO)."""
        opened, read, left = os.open, Path.read_bytes, [times]

        def fault(target):
            if str(target) == str(path) and left[0]:
                left[0] -= 1
                raise OSError(errno.EIO, "simulated EIO")
        return mock.patch.multiple("os", open=lambda target, *a, **k: fault(target) or opened(target, *a, **k)), \
            mock.patch.object(Path, "read_bytes", lambda target: fault(target) or read(target))

    def ready(self):
        self.turn("初始化")
        self.built()
        return self.index()

    def test_a_checkpoint_not_read_now_is_read_again_by_the_next_follow(self):
        index = self.ready()
        key = self.turn("归档正文", checkpoint={"completed": ["归档测试柚子"]})
        self.archive(key)
        first, second = self.failing(self.state / "checkpoints" / f"{key}.json")
        with first, second:
            self.assertEqual(index.follow(self.state), 1)
        self.assertEqual((self.found("归档正文"), self.found("归档测试柚子")), ([2], []), "its record's words, at once")
        self.assertEqual(index.retries(), {f"{key}.json": job_archive.month_of(read_job_record(
            job_archive.locate(self.state, f"{key}.json")))})
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("归档测试柚子"), [2], "read again though the journal noted nothing")
        self.assertEqual(index.retries(), {})
        self.assertEqual(index.follow(self.state), 0)

    def test_a_reconcile_reads_one_the_follows_gave_up_on(self):
        index = self.ready()
        key = self.turn("正文", checkpoint={"completed": ["检查点独有的词"]})
        first, second = self.failing(self.state / "checkpoints" / f"{key}.json")
        with mock.patch.object(turn_index, "RETRY_TRIES", 1), first, second:
            self.assertEqual(index.follow(self.state), 1)
        self.assertEqual((index.retries(), self.found("检查点独有的词")), ({}, []), "given up at once")
        self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.reconcile(self.state), 1, "a row made without its checkpoint is read again")
        self.assertEqual(self.found("检查点独有的词"), [2])

    def test_a_record_not_read_now_is_read_again_and_the_cursor_goes_on(self):
        index = self.ready()
        key = self.turn("新的一轮")
        first, second = self.failing(job_file(self.state, key))
        with first, second:
            self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.retries(), {f"{key}.json": ""})
        self.assertEqual(index.meta("cursor"), turn_index.position(self.state), "the cursor went past it, with it in retry")
        self.assertEqual(self.found("新的一轮"), [])
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual((self.found("新的一轮"), index.retries()), ([2], {}))

    def test_one_gone_meanwhile_leaves_retry(self):
        index = self.ready()
        key = self.turn("会被删的一轮")
        first, second = self.failing(job_file(self.state, key))
        with first, second:
            index.follow(self.state)
        job_file(self.state, key).unlink()
        self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.retries(), {})

    def test_a_checkpoint_written_after_its_turn_ended_is_read_by_a_reconcile(self):
        """The Bridge keeps the owner's answers in a turn's checkpoint after it ended (app/questions/questions.py): no journal
        line, the record as it was; the checkpoint's fingerprint changed, so a reconcile reads it again."""
        index = self.ready()
        key = self.turn("问完了", checkpoint={"phase": "等回答"})
        index.follow(self.state)
        path = self.state / "checkpoints" / f"{key}.json"
        path.write_text(json.dumps({"phase": "等回答", "saved_user_answers": {"answers": ["选青柠方案"]}}, ensure_ascii=False),
                        encoding="utf-8")
        self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.reconcile(self.state), 1)
        self.assertEqual(self.found("青柠方案"), [2])
        self.assertEqual(index.reconcile(self.state), 0)

    def stat_failing(self, path, times=1):
        """A stat of ``path`` failing ``times`` times with the disk's passing error (EIO): the file is there."""
        real, left = os.stat, [times]

        def stat(target, *args, **kwargs):
            if str(target) == str(path) and left[0]:
                left[0] -= 1
                raise OSError(errno.EIO, "simulated EIO")
            return real(target, *args, **kwargs)
        return mock.patch.object(os, "stat", stat)

    def test_a_new_record_a_stat_fails_on_is_looked_at_again(self):
        index = self.ready()
        key = self.turn("查属性失败的新一轮")
        with self.stat_failing(job_file(self.state, key)):
            self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.retries(), {f"{key}.json": ""}, "not taken for gone")
        self.assertEqual(index.meta("cursor"), turn_index.position(self.state))
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual((self.found("查属性失败的新一轮"), index.retries()), ([2], {}))

    def test_a_name_waiting_whose_stat_fails_waits_on(self):
        index = self.ready()
        key = self.turn("读两次才成")
        first, second = self.failing(job_file(self.state, key))
        with first, second:
            index.follow(self.state)
        with self.stat_failing(job_file(self.state, key)):
            self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(index.retries(), {f"{key}.json": ""}, "still to read")
        self.assertEqual(index.conn.execute("SELECT tries FROM retry").fetchone(), (2,))
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("读两次才成"), [2])

    def test_an_archived_turn_whose_stat_fails_keeps_its_row(self):
        """Noted again (a move, a rewrite) while a stat of its month's file fails: its words stay found, and it is looked at
        again."""
        index = self.ready()
        key = self.turn("归档后还要搜得到")
        self.archive(key)
        index.follow(self.state)
        self.assertEqual(self.found("归档后还要搜得到"), [2])
        name = f"{key}.json"
        with open(self.state / "jobs" / store.JOURNAL, "a", encoding="utf-8") as handle:
            handle.write(name + "\n")
        with self.stat_failing(job_archive.locate(self.state, name)):
            self.assertEqual(index.follow(self.state), 0)
        self.assertEqual(self.found("归档后还要搜得到"), [2], "its row as it was")
        self.assertEqual(list(index.retries()), [name])
        index.follow(self.state)
        self.assertEqual((self.found("归档后还要搜得到"), index.retries()), ([2], {}))

    def test_a_turn_just_archived_whose_archive_cannot_be_listed_keeps_its_row(self):
        """Archived by another process (the daily maintenance) within CACHE_SECONDS of this one reading the manifests, while the
        archive cannot be listed now (a passing error, or a listing that says not there what a stat finds): its words stay
        found and it waits in retry; the next follow finds it in its month."""
        index = self.ready()
        root, real = job_archive.folder(self.state), os.scandir
        for code in (errno.EIO, errno.ENOENT):
            words = f"刚归档还要搜得到{errno.errorcode[code]}"
            key = self.turn(words)
            index.follow(self.state)
            name, left = f"{key}.json", [1]

            def scandir(target="."):
                if Path(target) == root and left[0]:
                    left[0] -= 1
                    raise OSError(code, "simulated")
                return real(target)
            with mock.patch.object(job_archive, "CACHE_SECONDS", 3600.0):
                job_archive._forget(self.state)
                job_archive._index(self.state)  # The manifests as this process read them, before the move.
                stale = dict(job_archive._cache)
                self.archive(key)
                job_archive._cache.update(stale)
                with mock.patch.object(os, "scandir", scandir):
                    self.assertEqual(index.follow(self.state), 0, words)
                self.assertEqual(left, [0])
                self.assertEqual(len(self.found(words)), 1, "its row as it was")
                self.assertEqual(index.retries(), {name: ""})
                self.assertEqual(index.follow(self.state), 1)
            self.assertEqual(index.retries(), {})
            self.assertEqual(index.conn.execute("SELECT place FROM turns WHERE name = ?", (name,)).fetchone(),
                             (job_archive.month_of(read_job_record(job_archive.locate(self.state, name))),))
            self.assertEqual(len(self.found(words)), 1)

    def test_the_keeper_says_how_many_wait(self):
        index = self.ready()
        key = self.turn("一轮")
        logs, shutdown = [], threading.Event()
        shutdown.wait = lambda *a: True  # One round.
        path = turn_index.current(self.folder)
        first, second = self.failing(job_file(self.state, key))
        with first, second, self.assertRaises(turn_index.Stopped):
            turn_index.Keeper(self.state, logs.append).follow(index, path, self.folder, shutdown, lambda: False)
        self.assertTrue(any(line.startswith("turn index follow changed=0 rows=1 indexed=1 retry=1") for line in logs), logs)


class JournalTest(Case):
    """When the journal cannot say what changed, a reconcile by fingerprint finds it."""

    def ready(self):
        self.turn("建库时就有的")
        self.built()
        return self.index()

    def test_a_journal_removed_by_maintenance(self):
        index = self.ready()
        self.turn("删 journal 前写的")
        (self.state / "jobs" / store.JOURNAL).unlink()
        self.assertIsNone(index.follow(self.state))
        self.assertEqual(index.reconcile(self.state), 1)
        self.assertEqual(self.found("删 journal 前写的"), [2])
        self.turn("删了以后写的")  # A new journal: read from its start.
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("删了以后写的"), [3])

    def test_a_journal_cut_shorter(self):
        index = self.ready()
        self.turn("变短前写的")
        path = self.state / "jobs" / store.JOURNAL
        with open(path, "r+b") as handle:
            handle.truncate(3)
        self.assertIsNone(index.follow(self.state))
        index.reconcile(self.state)
        self.assertEqual(self.found("变短前写的"), [2])

    def test_another_journal_under_the_same_inode(self):
        index = self.ready()
        path = self.state / "jobs" / store.JOURNAL
        offset = index.meta("cursor")[1]
        self.turn("同一个 inode 的新 journal")
        with open(path, "r+b") as handle:  # Same inode, as long as before, other lines first.
            data = handle.read()
            handle.seek(0)
            handle.write(b"x" * offset + data[offset:])
        self.assertIsNone(index.follow(self.state))

    def test_a_relist_line(self):
        index = self.ready()
        self.turn("RELIST 前写的")
        with open(self.state / "jobs" / store.JOURNAL, "ab") as handle:
            handle.write(f"{store.RELIST}\n".encode())
        self.assertIsNone(index.follow(self.state))

    def test_a_line_being_appended_is_read_next_time(self):
        index = self.ready()
        key = self.turn("半行")
        path = self.state / "jobs" / store.JOURNAL
        whole = path.read_bytes()
        cut = whole[:-3]  # The last line not ended yet.
        path.write_bytes(cut)
        self.assertEqual(index.follow(self.state), 0)
        path.write_bytes(whole)
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("半行"), [2])
        self.assertEqual(key, "k2")

    def test_written_while_the_bridge_was_away(self):
        """Another process (a task runner) writes a record while no Bridge follows: the next follows from the cursor."""
        index = self.ready()
        index.close()
        script = ("import sys; from pathlib import Path; from covey.core import store; from covey.core.jobs import upsert_job_record;"
                  "upsert_job_record(Path(sys.argv[1]), 'runner-1', chat_id='oc_dm', topic_id='a1'*16, job_id=9, status='done',"
                  " final_text='Bridge 不在时任务进程写的'); store.flush_notes()")
        subprocess.run([sys.executable, "-B", "-c", script, str(self.state)], check=True, cwd=str(turn_index.ROOT),
                       env={**os.environ, "PYTHONPATH": str(turn_index.ROOT)})
        index = self.index()
        self.assertEqual(index.follow(self.state), 1)
        self.assertEqual(self.found("Bridge 不在时"), [9])

    def test_a_reconcile_mends_rows_changed_behind_its_back(self):
        index = self.ready()
        key = self.turn("被改坏的行")
        index.follow(self.state)
        with index.conn:
            index.conn.execute("UPDATE turns SET size=size+1 WHERE name=?", (f"{key}.json",))
            index.conn.execute("INSERT INTO turns(name, place, chat, job) VALUES('ghost.json', '', ?, 99)", (CHAT,))
        self.assertEqual(index.reconcile(self.state), 2)
        self.assertNotIn("ghost.json", index._known())
        self.assertEqual(self.found("被改坏的行"), [2])
        self.assertEqual(index.reconcile(self.state), 0)

    def test_a_reconcile_once_due(self):
        index = self.ready()
        with index.conn:
            index._set("reconciled_at", time.time() - turn_index.RECONCILE_SECONDS - 1)
        keeper, shutdown = turn_index.Keeper(self.state, [].append), threading.Event()
        shutdown.wait = lambda *a: True  # One round.
        path = turn_index.current(self.folder)
        with mock.patch.object(turn_index.Index, "reconcile", return_value=0) as reconcile, \
                self.assertRaises(turn_index.Stopped):
            keeper.follow(index, path, self.folder, shutdown, lambda: False)
        reconcile.assert_called_once()


class GenerationTest(Case):
    def test_a_build_stopped_half_way_is_never_used_and_goes_at_the_next(self):
        for number in range(1, 2 * turn_index.BATCH + 2):
            self.turn(f"第 {number} 个结论")
        good = self.built()
        partial = turn_index.next_generation(self.folder)
        asked = iter(range(10))
        with self.assertRaises(turn_index.Stopped):
            turn_index.build(self.state, partial, stop=lambda: next(asked) >= 2)
        self.assertEqual(turn_index._open(partial)[1], "not built")
        self.assertEqual(turn_index.current(self.folder), good)  # The pointer still names the old one.
        Path(f"{partial}-wal").write_bytes(b"left over")
        self.assertGreater(turn_index.next_generation(self.folder).name, partial.name)  # Not the leftover's name.
        turn_index._sweep(self.folder, turn_index.current(self.folder))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), [f"current-v{turn_index.SCHEMA}", good.name])

    def test_a_build_child_killed_half_way(self):
        for number in range(1, 1501):
            write_job(self.state, f"k{number}", chat_id=CHAT, topic_id="a1" * 16, job_id=number, status="done",
                      final_text=f"第 {number} 个结论 " + "长" * 400)
        store.flush_notes()
        good = self.built()
        target = turn_index.next_generation(self.folder)
        child = subprocess.Popen([sys.executable, "-B", "-m", "covey.core.turn_index", "build", str(self.state), str(target),
                                  str(os.getpid())], cwd=str(turn_index.ROOT), env={**os.environ, "PYTHONPATH": str(turn_index.ROOT)},
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while not target.exists() and time.monotonic() < deadline and child.poll() is None:
            time.sleep(0.005)
        child.send_signal(signal.SIGKILL)
        child.wait()
        self.assertEqual(turn_index.current(self.folder), good)  # Only the Bridge names a generation, once built.
        logs = []
        keeper = turn_index.Keeper(self.state, logs.append)
        made = keeper.build(self.folder, threading.Event())
        self.assertGreater(made.name, target.name)
        self.assertEqual(turn_index.current(self.folder), made)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), [turn_index.BUILD_LOG, f"current-v{turn_index.SCHEMA}", made.name])
        self.assertEqual(self.found("第 1500 个结论"), [1500])
        self.assertRegex(logs[-1], rf"^turn index built {made.name} rows=1500 indexed=1500 ms=\d+$")

    def test_a_child_whose_bridge_is_gone_stops(self):
        self.turn("x")
        target = turn_index.next_generation(self.folder)
        with mock.patch.object(os, "nice") as nice:  # Not this test process's priority.
            code = turn_index.main(["build", str(self.state), str(target), str(os.getppid() + 999999)])
        nice.assert_called_once_with(turn_index.NICE)
        self.assertEqual(code, 3)
        self.assertEqual(turn_index._open(target)[1], "not built")

    def test_another_schema_has_its_own_and_goes_once_this_one_is_built(self):
        self.turn("x")
        old = self.folder / "v0-g9999999999999999.sqlite"
        old.write_bytes(b"old release")
        Path(f"{old}-shm").write_bytes(b"old")
        (self.folder / "current-v0").write_text(json.dumps({"file": old.name}))
        self.assertIsNone(turn_index.current(self.folder))  # Not this schema's pointer.
        made = turn_index.Keeper(self.state, [].append).build(self.folder, threading.Event())
        self.assertEqual(made.name, f"v{turn_index.SCHEMA}-g10000000000000000.sqlite")  # A number no file there has.
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()),
                         [turn_index.BUILD_LOG, f"current-v{turn_index.SCHEMA}", made.name])

    def test_one_built_before_this_boot_or_unreadable_is_built_again(self):
        self.turn("x")
        made = self.built()
        with mock.patch.object(procfs, "boot_id", return_value="another-boot"):
            self.assertEqual(turn_index._open(made)[1], "built before this boot")
        made.write_bytes(b"not a database")
        self.assertTrue(turn_index._open(made)[1].startswith("unreadable"))

    def test_one_that_is_no_database_is_closed_at_once(self):
        """A generation SQLite refuses is closed when it is found so, not when the collector gets to the connection: its handle
        would keep the file (and the space under it) while the next build sweeps it away."""
        made = self.built()
        made.write_bytes(b"not a database")

        def opened():
            return [path for path in Path("/proc/self/fd").iterdir()
                    if os.path.realpath(path).startswith(str(self.folder.resolve()) + "/")]
        gc.disable()  # The connection of a failed Index sits in a reference cycle (the exception's frames) until a collection.
        try:
            self.assertTrue(turn_index._open(made)[1].startswith("unreadable"))
            with self.assertRaises(sqlite3.DatabaseError):
                turn_index.Index(made)
            self.assertEqual(opened(), [])
        finally:
            gc.enable()

    def test_one_whose_meta_is_no_json_is_closed_at_once(self):
        made = self.built()
        conn = sqlite3.connect(str(made))
        with conn:
            conn.execute("UPDATE meta SET v='{not json' WHERE k='built'")
        conn.close()

        def opened():
            return [path for path in Path("/proc/self/fd").iterdir()
                    if os.path.realpath(path).startswith(str(self.folder.resolve()) + "/")]
        gc.disable()
        try:
            self.assertTrue(turn_index._open(made)[1].startswith("unreadable: JSONDecodeError"))
            self.assertEqual(opened(), [])
        finally:
            gc.enable()

    def test_the_keeper_sweeps_what_a_build_s_sweep_left(self):
        """The sweep after a build failed or did not run: the Keeper, under its lock with a good generation, sweeps."""
        self.turn("留下的旧库")
        made = self.built()
        old = self.folder / "v0-g1.sqlite"
        old.write_bytes(b"old release")
        (self.folder / "current-v0").write_text(json.dumps({"file": old.name}))
        cut = self.folder / f"v{turn_index.SCHEMA}-g2.sqlite"
        cut.write_bytes(b"cut short")
        shutdown = threading.Event()
        shutdown.wait = lambda *a: True  # One round.
        turn_index.Keeper(self.state, [].append).keep(self.folder, shutdown)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir() if turn_index.GENERATION.fullmatch(path.name)
                                or path.name.startswith("current-v")), sorted([made.name, f"current-v{turn_index.SCHEMA}"]))
        self.assertEqual(self.found("留下的旧库"), [1])

    def test_the_keeper_builds_follows_and_stops(self):
        """The whole thread: a child builds the first generation, the journal brings a new turn, shutdown stops it."""
        self.turn("建库前的结论")
        logs, shutdown = [], threading.Event()
        keeper = turn_index.Keeper(self.state, logs.append)
        with mock.patch.multiple(turn_index, BUILD_DELAY=0, FOLLOW_SECONDS=0.05):
            thread = threading.Thread(target=keeper.run, args=(shutdown,))
            thread.start()
            try:
                deadline = time.monotonic() + 60
                while turn_index.current(self.folder) is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(self.found("建库前的结论"), [1])
                self.turn("建库后的结论")
                while not turn_index.older(self.state, ["建库后的结论"], [CHAT]).turns and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(self.found("建库后的结论"), [2])
                self.assertEqual(turn_index.status(self.state), "")
                # A second keeper of the same index waits: the first holds the lock.
                other, stopped = turn_index.Keeper(self.state, [].append), threading.Event()
                with mock.patch.object(turn_index, "RETRY_SECONDS", 0):
                    stopped.wait = lambda *a: True
                    other.run(stopped)
                self.assertEqual(turn_index.status(self.state), "本机的老对话全文索引正由另一个 Bridge 进程维护")
            finally:
                shutdown.set()
                thread.join(30)
                turn_index._status.clear()
        self.assertFalse(thread.is_alive())
        self.assertTrue(any(re.match(rf"turn index built v{turn_index.SCHEMA}-g\d+\.sqlite rows=1 indexed=1 ms=", line)
                            for line in logs), logs)
        self.assertTrue(any(line.startswith("turn index follow changed=1 rows=2 indexed=2") for line in logs), logs)

    def test_local_cache_cold_start_creates_nested_parent_rebuilds_if_wiped_and_forwards_environ(self):
        import shutil
        import stat
        import tempfile

        local_base = "/var/tmp" if Path("/var/tmp").is_dir() else None
        tmp_xdg = tempfile.TemporaryDirectory(dir=local_base)
        self.addCleanup(tmp_xdg.cleanup)
        custom_xdg = Path(tmp_xdg.name) / "custom-xdg-cache"
        custom_xdg.mkdir(mode=0o700)
        custom_env = {"XDG_CACHE_HOME": str(custom_xdg)}
        with mock.patch.object(procfs, "filesystem", return_value="nfs4"):
            folder, where = turn_index.place(self.state, environ=custom_env)
        self.assertEqual(where, turn_index.LOCAL_CACHE)
        self.assertIsNotNone(folder)
        self.assertTrue(folder.is_relative_to(custom_xdg / "covey"), f"environ XDG_CACHE_HOME ignored: {folder}")
        self.assertFalse(folder.parent.exists(), "precondition: core-<key> parent does not exist yet")

        # Cold-start Keeper._make must create nested parents 0o700 instead of raising FileNotFoundError.
        turn_index.Keeper._make(folder, turn_index.LOCAL_CACHE)
        self.assertTrue(folder.is_dir())
        self.assertEqual(stat.S_IMODE(folder.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

        # Wiping the cache folder at runtime before build must auto-recreate it cleanly.
        shutil.rmtree(folder.parent)
        self.assertFalse(folder.exists())
        keeper = turn_index.Keeper(self.state, [].append)
        shutdown = threading.Event()
        self.turn("缓存重建验证")
        built = keeper.build(folder, shutdown, where=turn_index.LOCAL_CACHE)
        self.assertIsNotNone(built)
        self.assertTrue(folder.is_dir())

        # macOS network mounts (e.g. lifs) reported by fs.inspect().tier=="network" must return LOCAL_CACHE.
        from covey.state import fs
        fake_net = fs.FsInfo(
            path=str(self.state), mountpoint="/Volumes/net", fstype="lifs",
            tier="network", volatile=False, readonly=False, noexec=False, writable=True, avail_bytes=10**9,
        )
        fake_local = fs.FsInfo(
            path=str(custom_xdg), mountpoint="/", fstype="apfs",
            tier="local", volatile=False, readonly=False, noexec=False, writable=True, avail_bytes=10**10,
        )
        with mock.patch.object(turn_index.sys, "platform", "darwin"), \
                mock.patch.object(procfs, "filesystem", return_value=None), \
                mock.patch.object(fs, "inspect", side_effect=lambda p, **_kw: fake_net if Path(p) == self.state else fake_local):
            mac_folder, mac_where = turn_index.place(self.state, environ=custom_env)
        self.assertEqual(mac_where, turn_index.LOCAL_CACHE, f"macOS lifs network volume misclassified as {mac_where}")
        self.assertIsNotNone(mac_folder)


if __name__ == "__main__":
    unittest.main()
