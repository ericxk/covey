"""搜更早的对话 (``history_search``, docs/web.md 数据约定 v105, app/web/web_history_search.py): the page's words split as the page
splits them, every turn this machine keeps searched (jobs/ and the 老对话全文索引) in what the page shows, grouped by topic, and the
answer riding the ack in a lane of its own; the same search within 30 seconds is not done twice."""
from __future__ import annotations

import json
import os
import re
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir, write_job, write_topic
from covey.app.butler import butler_search
from covey.app.web import web_history_search as hs
from covey.app.web import web_sync as app_web
from covey.core import butler, butler_tracks, collab, file_lock, job_archive, jobs, procfs, projects, store, turn_index, web_sync
from covey.core.history_storage import append_history
from covey.core.jobs import job_file, read_job_record
from covey.core.state import write_json
from test_web_sync import CHAT as WEB_CHAT, WebCase

CHAT, GROUP, HIDDEN = "oc_dm", "oc_group", "oc_hidden"
SHOWN = {GROUP: {"key": "c_group00001", "name": "发布群"}}
PID = "p01hs0001"
API = Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts"
SEARCH_TS = Path(__file__).resolve().parents[1] / "web" / "shared" / "search.ts"


def ask(query, **extra):
    return hs.request({"query": query, **extra})


class RequestTest(unittest.TestCase):
    def test_words_are_split_as_the_page_splits_them(self):
        terms = hs.terms_of("  Ｓｑｌｉｔｅ  报错 T 514 #12 514 sqlite ")
        self.assertEqual([(t.text, t.number, t.code) for t in terms],
                         [("sqlite", None, False), ("报错", None, False), ("t514", 514, True), ("t12", 12, True),
                          ("514", 514, False)])
        self.assertEqual(len(hs.terms_of(" ".join(f"w{n}" for n in range(10)))), hs.TERMS_MOST)
        self.assertEqual(hs.terms_of("x" * 300)[0].text, "x" * hs.TERM_CHARS)
        # The same limits as web/shared/search.ts.
        text = SEARCH_TS.read_text(encoding="utf-8")
        for name, value in (("SEARCH_TERMS_MOST", hs.TERMS_MOST), ("SEARCH_TERM_CHARS", hs.TERM_CHARS),
                            ("SEARCH_QUERY_CHARS", hs.QUERY_CHARS)):
            self.assertIn(f"export const {name} = {value};", text)

    def test_a_payload_is_checked_once(self):
        req = ask("报错 sqlite")
        self.assertEqual((req.project, req.limit), ("", hs.LIMIT))
        self.assertEqual(ask("报错", project_key=PID, limit=hs.LIMIT_MOST).limit, hs.LIMIT_MOST)
        for payload, words in (({"query": "报错", "topic": "x"}, "history_search 不认识 topic"),
                               ({}, "要带要搜的词"), ({"query": "  "}, "要带要搜的词"), ({"query": 12}, "要带要搜的词"),
                               ({"query": "a\0b"}, "控制字符或不完整的字"),
                               ({"query": "T514"}, "至少要带一个不是 T 号的词"),
                               ({"query": "报错", "project_key": "P/1"}, "project_key 不对"),
                               ({"query": "报错", "project_key": None}, "project_key 不对"),
                               ({"query": "报错", "limit": 0}, "limit 要是 1 到 50"), ({"query": "报错", "limit": 51}, "limit 要是 1 到 50"),
                               ({"query": "报错", "limit": True}, "limit 要是 1 到 50"), ({"query": "报错", "limit": 2.0}, "limit 要是 1 到 50"),
                               ({"query": "报错", "scope": "other"}, "scope 不对"),
                               ({"query": "报错", "layer": "bad"}, "layer 不对"),
                               ({"query": "报错", "status": "bad"}, "status 不对"),
                               ({"query": "报错", "time": "90d"}, "time 不对"),
                               ({"query": "报错", "after": -1}, "after 不对"),
                               ({"query": "报错", "desk": "archived"}, "desk 不对"),
                               ({"query": "报错", "offset": -1}, "offset 要是 0 到 500"),
                               ({"query": "报错", "offset": 501}, "offset 要是 0 到 500")):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, words):
                hs.request(payload)
        # Single-character words and structured filters are accepted and normalized.
        single = ask("锁", scope="butler", layer="topic", status="result", time="7d", desk="open", offset=10)
        self.assertEqual((single.scope, single.layer, single.status, single.time_range, single.desk, single.offset),
                         ("butler", "topic", "result", "7d", "open", 10))

    def test_white_space_digits_and_unfit_characters_as_the_page_has_them(self):
        # The same cases in web/scripts/history-search.test.mjs: the page's server and Covey split them alike.
        for query, words in (("t١٢٣ 报错", [("t١٢٣", None, False), ("报错", None, False)]),
                             ("t ١٢٣ 报错", [("t", None, False), ("١٢٣", None, False), ("报错", None, False)]),
                             ("ab\ufeffcd", [("ab", None, False), ("cd", None, False)]),
                             ("t\u3000 12 锁", [("t12", 12, True), ("锁", None, False)])):
            with self.subTest(query=query):
                self.assertEqual([(t.text, t.number, t.code) for t in hs.terms_of(query)], words)
        for query in ("\x1c\x1c", "\x85\x85", "\ud800\ud800\ud800", "报错\x7f", "a\x00b"):
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "搜的词里有控制字符或不完整的字，删掉再搜"):
                ask(query)
        self.assertEqual(ask("报错\t锁超时\n").terms[1].text, "锁超时")

    def test_the_limits_are_the_pages(self):
        api = API.read_text(encoding="utf-8")
        for name, value in (("HISTORY_SEARCH_LIMIT", hs.LIMIT), ("HISTORY_SEARCH_LIMIT_MOST", hs.LIMIT_MOST),
                            ("HISTORY_SEARCH_HITS_SHOWN", hs.HITS_SHOWN), ("HISTORY_SEARCH_WORD_CHARS", hs.WORD_CHARS)):
            self.assertIn(f"export const {name} = {value};", api)
        self.assertIn(f"export const HISTORY_SEARCH_REUSE_MS = {int(hs.REUSE_SECONDS * 1000):_};", api)
        self.assertEqual(re.findall(r"'(\w+)'", re.search(r"HISTORY_SEARCH_ARCHIVE = \[(.*?)\]", api).group(1)),
                         [hs.SEARCHED, hs.BUILDING, hs.UNAVAILABLE, hs.NONE])


class Fixture:
    def setUp(self):
        self.state = state_dir(self)
        self.env = SimpleNamespace(state_dir=self.state)
        self.addCleanup(butler_search._checkpoints.clear)
        self.addCleanup(hs._answers.clear)
        self.jobs = 0

    def topic(self, topic_id, number, *turns, chat=CHAT, **fields):
        """A topic and its turns, each (owner's words, result, checkpoint or None, seconds since 2026-11-01); job ids go up in
        the order written."""
        write_topic(self.state, topic_id=topic_id, chat_id=chat, topic_number=number, harness_id="claude", **fields)
        append_history(self.state / "topics" / topic_id / "history.jsonl", "user", f"话题 {number} 的第一句")
        for user_text, final_text, checkpoint, at in turns:
            self.jobs += 1
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793462400 + at))
            record = {"chat_id": chat, "topic_id": topic_id, "job_id": self.jobs, "status": "done", "user_text": user_text,
                      "final_text": final_text, "created_at": stamp}
            if checkpoint is not None:
                path = self.state / "checkpoints" / f"k{self.jobs}.json"
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
                record["checkpoint_path"] = str(path)
            with mock.patch.object(jobs, "utc_now_iso", return_value=stamp):  # The record's updated_at: when the turn was.
                write_job(self.state, f"k{self.jobs}", **record)

    def search(self, query, shown=SHOWN, **extra):
        return hs.search(self.env, CHAT, shown, ask(query, **extra))


class SearchTest(Fixture, unittest.TestCase):
    def seed(self):
        self.topic("a1" * 16, 1, ("先看看 sqlite 的报错", "看完了：锁超时", None, 100),
                   ("再查一次", "Sqlite 的报错是 database is locked", {"next_step": "换 WAL"}, 200))
        self.topic("b2" * 16, 2, ("整理清单", "清单在本地", {"phase": "整理 SQLite 报错清单"}, 300), origin={"title": "清单"})
        # The butler's own turn is included in default scope="all"; a 咨询通道's, another chat's and a group the page does not show: never searched.
        bmain = butler.butler_topic_id(CHAT)
        stamp_butler = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793462400 + 50))
        with mock.patch.object(jobs, "utc_now_iso", return_value=stamp_butler):
            write_job(self.state, "main-1", chat_id=CHAT, topic_id=bmain, job_id=90, status="done",
                      user_text="sqlite 报错", final_text="sqlite 报错", created_at=stamp_butler)
        write_job(self.state, "ch-1", chat_id=CHAT, topic_id=collab.CHANNEL_PREFIX + "x1-abcdef01", job_id=91, status="done",
                  user_text="sqlite 报错", final_text="sqlite 报错")
        self.topic("c3" * 16, 3, ("sqlite 报错", "别人的", None, 400), chat="oc_other")
        self.topic("d4" * 16, 4, ("sqlite 报错", "没展示的群", None, 500), chat=HIDDEN)

    def test_every_word_in_a_turn_of_what_the_page_shows(self):
        self.seed()
        bmain = butler.butler_topic_id(CHAT)
        found = self.search("SQLite 报错")
        self.assertEqual(found["terms"], ["sqlite", "报错"])
        self.assertEqual(found["total"], 4)
        self.assertEqual((found["archive"], found["archive_note"], found["more"]), (hs.NONE, "", False))
        self.assertIsInstance(found["ms"], int)
        # Newest first: T2's turn (in its checkpoint), then T1's two turns, then butler's turn.
        self.assertEqual([group["topic_key"] for group in found["groups"]], ["b2" * 16, "a1" * 16, bmain])
        t2, t1, bgrp = found["groups"]
        self.assertEqual((bgrp["kind"], bgrp["title"], bgrp["count"]), ("butler", "大厅 · 管家", 1))
        self.assertEqual({key: t2[key] for key in ("number", "title", "kind", "project_key", "chat", "count")},
                         {"number": 2, "title": "清单", "kind": "topic", "project_key": None, "chat": "", "count": 1})
        self.assertEqual(t2["hits"], [{"job_id": "3", "turn": 1, "role": "agent", "where": "检查点阶段",
                                       "snippet": "整理 SQLite 报错清单", "at": t2["at"], "archived": False}])
        self.assertEqual([(hit["job_id"], hit["turn"], hit["role"], hit["where"]) for hit in t1["hits"]],
                         [("2", 2, "agent", "结果"), ("1", 1, "owner", "用户的话")])
        self.assertEqual(t1["hits"][0]["snippet"], "Sqlite 的报错是 database is locked")
        self.assertEqual(t1["at"], t1["hits"][0]["at"])
        self.assertGreater(t1["hits"][0]["at"], t1["hits"][1]["at"])
        # The words may be in different fields of the turn (T1's first: the owner's words and the result), not in two turns.
        self.assertEqual(self.search("sqlite 锁超时")["total"], 1)
        self.assertEqual(self.search("database 清单")["total"], 0)

    def test_a_shown_groups_topic_but_not_a_proxy_contacts(self):
        self.seed()
        self.topic("e5" * 16, 5, ("群里也有 sqlite 报错", "好", None, 600), chat=GROUP)
        self.topic("f6" * 16, 6, ("代答 sqlite 报错", "好", None, 700), chat=GROUP, proxy={"contact": "c1", "chat_id": GROUP})
        found = self.search("sqlite 报错")
        self.assertEqual([(group["topic_key"], group["chat"]) for group in found["groups"]][0], ("e5" * 16, "c_group00001"))
        self.assertNotIn("f6" * 16, [group["topic_key"] for group in found["groups"]])
        self.assertEqual(self.search("sqlite 报错", shown={})["total"], 4)  # The page shows no group: group excluded, butler kept.

    def test_a_checkpoint_s_dict_is_shown_as_its_values(self):
        gist = {"essence": "修网页搜索摘录", "goal": "摘录里不见花括号", "involves": "core/turn_index.py", "related": ["T12"]}
        self.topic("a1" * 16, 1, ("修一下", "改好了", {"topic_gist": gist, "requires_user": False}, 100))
        [hit] = self.search("摘录 花括号")["groups"][0]["hits"]
        self.assertEqual((hit["where"], hit["role"], hit["snippet"]),
                         ("检查点话题要点", "agent", "修网页搜索摘录 · 摘录里不见花括号 · core/turn_index.py · T12"))
        for key in ("essence", "involves", "false"):  # Keys and flags are no words of a turn.
            self.assertEqual(self.search(key)["total"], 0, key)

    def test_on_a_tie_what_was_said_is_shown_before_the_checkpoint(self):
        self.topic("a1" * 16, 1, ("看看 sqlite 部署", "好", {"phase": "sqlite 部署中"}, 100),
                   ("别的", "sqlite 部署好了", {"phase": "sqlite 部署完"}, 200))
        hits = self.search("sqlite 部署")["groups"][0]["hits"]
        self.assertEqual([(hit["job_id"], hit["where"], hit["role"]) for hit in hits],
                         [("2", "结果", "agent"), ("1", "用户的话", "owner")])
        # More of the words in the checkpoint: shown there.
        self.topic("b2" * 16, 2, ("看看 redis", "好", {"phase": "redis 迁移"}, 300))
        [hit] = self.search("redis 迁移")["groups"][0]["hits"]
        self.assertEqual((hit["where"], hit["snippet"]), ("检查点阶段", "redis 迁移"))

    def test_a_long_result_is_cut_around_the_word(self):
        self.topic("a1" * 16, 1, ("问", "前" * 100 + "关键字" + "后" * 200, None, 100))
        hit = self.search("关键字")["groups"][0]["hits"][0]
        self.assertEqual(hit["snippet"], "…" + "前" * 40 + "关键字" + "后" * 77 + "…")

    def test_a_topics_number_as_written_and_as_a_word(self):
        self.seed()
        self.assertEqual([group["number"] for group in self.search("T2 报错")["groups"]], [2])
        self.assertEqual([group["number"] for group in self.search("#1 报错")["groups"]], [1])
        # A plain number: in the words or the topic's number, with another word in the words.
        self.assertEqual([group["number"] for group in self.search("2 报错")["groups"]], [2])
        self.assertEqual(self.search("200 报错")["total"], 0)

    def test_a_project_and_its_lead(self):
        self.seed()
        self.topic("e5" * 16, 5, ("专项里的 sqlite 报错", "好", None, 600), project={"id": PID, "role": projects.MEMBER})
        lead = projects.lead_topic_id(CHAT, PID)
        write_json(projects.record_path(self.state, PID), {"name": "数据库", "chat_id": CHAT, "lead_topic_id": lead})
        self.topic(lead, None, ("负责人那里也说 sqlite 报错", "好", None, 650), project={"id": PID, "role": projects.LEAD})
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            found = self.search("sqlite 报错", project_key=PID)
        self.assertEqual([(g["topic_key"], g["kind"], g["project_key"], g["number"], g["title"]) for g in found["groups"]],
                         [(lead, "lead", PID, None, "数据库 · 负责人"), ("e5" * 16, "topic", PID, 5, "话题 5 的第一句")])
        self.assertEqual(found["total"], 2)

    def test_a_limit_of_topics_and_the_newest_turns_of_each(self):
        self.topic("a1" * 16, 1, *[(f"第 {n} 次 sqlite", "好", None, n) for n in range(5)])
        for n in range(2, 6):
            self.topic(f"{n:02d}" * 16, n, ("sqlite", "好", None, 100 + n))
        found = self.search("sqlite", limit=3)
        self.assertEqual((found["total"], found["more"]), (9, True))
        self.assertEqual([group["number"] for group in found["groups"]], [5, 4, 3])
        # Pagination via offset returns the remaining topics cleanly without duplicates.
        page2 = self.search("sqlite", limit=3, offset=3)
        self.assertEqual([group["number"] for group in page2["groups"]], [2, 1])
        self.assertFalse(page2["more"])
        # Single-character word search is now supported directly.
        single = self.search("次")
        self.assertEqual([g["number"] for g in single["groups"]], [1])
        self.assertEqual(single["groups"][0]["count"], 5)
        one = self.search("sqlite 次")["groups"][0]
        self.assertEqual((one["count"], [hit["turn"] for hit in one["hits"]]), (5, [5, 4, 3]))

    def test_butler_scope_layers_status_time_desk_and_fuzzy_engineering_fields(self):
        # Independent topic with repo, gist.json, commit hash, artifact and desk_state=closed
        tid_loose = "a1" * 16
        self.topic(
            tid_loose,
            10,
            ("排查 web_history_search 性能", "已交付", {"artifacts": ["/abs/search_report.md"], "delivery": {"commit": "a1b2c3d4e5f6", "deployed": "deployed"}}, 1000),
            origin={"title": "统一全库检索优化"},
            repos=[{"name": "covey-core", "branch": "feat/search"}],
            desk_state="closed",
        )
        write_json(self.state / "topics" / tid_loose / "gist.json", {
            "essence": "打通侧栏与全站检索引擎",
            "goal": "补齐仓库与产物字段",
            "involves": "web_history_search.py",
        })
        # Project member topic (failed/stopped)
        tid_proj = "b2" * 16
        write_json(projects.record_path(self.state, PID), {"name": "体验专项", "chat_id": CHAT, "lead_topic_id": projects.lead_topic_id(CHAT, PID)})
        write_topic(self.state, topic_id=tid_proj, chat_id=CHAT, topic_number=11, harness_id="claude", project={"id": PID, "role": projects.MEMBER})
        stamp_p1 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793462400 + 1100))
        with mock.patch.object(jobs, "utc_now_iso", return_value=stamp_p1):
            write_job(self.state, "k-p1", chat_id=CHAT, topic_id=tid_proj, job_id=20, status="failed", user_text="检索报错", final_text="报错停住了",
                      created_at=stamp_p1)
        # Project lead topic
        lead = projects.lead_topic_id(CHAT, PID)
        self.topic(lead, None, ("负责人统筹检索改造", "收到", None, 1200), project={"id": PID, "role": projects.LEAD})
        # Group topic
        self.topic("g3" * 16, 12, ("群里聊检索", "好", None, 1300), chat=GROUP)
        # Butler main + parallel track slot
        bmain = butler.butler_topic_id(CHAT)
        bslot = butler_tracks._slots(CHAT)[1]
        stamp_b1 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793462400 + 1150))
        stamp_b2 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1793462400 + 1160))
        with mock.patch.object(jobs, "utc_now_iso", return_value=stamp_b1):
            write_job(self.state, "b-main", chat_id=CHAT, topic_id=bmain, job_id=30, status="done", user_text="管家查检索", final_text="管家已记下",
                      created_at=stamp_b1)
        with mock.patch.object(jobs, "utc_now_iso", return_value=stamp_b2):
            write_job(self.state, "b-slot", chat_id=CHAT, topic_id=bslot, job_id=31, status="done", user_text="管家平行槽检索", final_text="平行槽回复",
                      created_at=stamp_b2)

        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            # 1. scope="butler" excludes group & project topics and includes butler + private loose topics
            butler_scope = self.search("检索", scope="butler")
            keys_bs = {g["topic_key"] for g in butler_scope["groups"]}
            self.assertIn(bmain, keys_bs)
            self.assertIn(tid_loose, keys_bs)
            self.assertNotIn("g3" * 16, keys_bs)
            self.assertNotIn(tid_proj, keys_bs)
            self.assertNotIn(lead, keys_bs)
            bgroup = next(g for g in butler_scope["groups"] if g["topic_key"] == bmain)
            self.assertEqual((bgroup["kind"], bgroup["title"], bgroup["count"]), ("butler", "大厅 · 管家", 2))

            # 2. Layer filters: butler / project / topic / project_topic
            self.assertEqual([g["kind"] for g in self.search("检索", layer="butler")["groups"]], ["butler"])
            self.assertEqual([g["kind"] for g in self.search("检索", layer="project")["groups"]], ["lead"])
            self.assertEqual([g["topic_key"] for g in self.search("检索", layer="project_topic")["groups"]], [tid_proj])
            self.assertEqual({g["topic_key"] for g in self.search("检索", layer="topic")["groups"]}, {tid_loose, "g3" * 16})

            # 3. Status & desk_state & time after filters
            self.assertEqual([g["topic_key"] for g in self.search("检索", status="stopped")["groups"]], [tid_proj])
            with mock.patch("covey.app.web.web_history_search.time.time", return_value=1793462400 + 2000):
                self.assertEqual([g["topic_key"] for g in self.search("检索", desk="closed")["groups"]], [tid_loose])
                self.assertNotIn(tid_loose, {g["topic_key"] for g in self.search("检索", desk="open")["groups"]})
            self.assertEqual([g["topic_key"] for g in self.search("检索", after=1793462400 + 1250)["groups"]], ["g3" * 16])

            # 4. Engineering fields + fuzzy tolerance (separator-free, typo, short/long commit hash, gist.json, repo, artifact)
            self.assertEqual([g["topic_key"] for g in self.search("covey-core search_report.md")["groups"]], [tid_loose])
            self.assertEqual([g["topic_key"] for g in self.search("web-history-search")["groups"]], [tid_loose])
            self.assertEqual([g["topic_key"] for g in self.search("a1b2c3d4e5f67890")["groups"]], [tid_loose])
            self.assertEqual([g["topic_key"] for g in self.search("打通侧栏 产物字段")["groups"]], [tid_loose])
        self.assertEqual([g["topic_key"] for g in self.search("全库检索")["groups"]], [tid_loose])  # CJK ordered-window fuzzy
        self.assertEqual([g["topic_key"] for g in self.search("coveycore")["groups"]], [tid_loose])  # compact match

    def test_r2_status_enum_archive_latest_status_and_post_status_fuzzy(self):
        # P0-3 (B1): 真实状态枚举全覆盖（waiting_user / waiting_workspace / cancel_requested / continued）
        for idx, (tid, st) in enumerate((
            ("11" * 16, "waiting_user"),
            ("22" * 16, "waiting_workspace"),
            ("33" * 16, "cancel_requested"),
            ("44" * 16, "continued"),
        ), start=1):
            write_topic(self.state, topic_id=tid, chat_id=CHAT, topic_number=100 + idx, harness_id="claude")
            write_job(self.state, f"st-{idx}", chat_id=CHAT, topic_id=tid, job_id=200 + idx, status=st,
                      user_text="枚举验收词", final_text="状态覆盖")
        self.assertEqual({g["topic_key"] for g in self.search("枚举验收词", status="waiting")["groups"]}, {"11" * 16, "22" * 16})
        self.assertEqual({g["topic_key"] for g in self.search("枚举验收词", status="running")["groups"]}, {"33" * 16})
        self.assertEqual({g["topic_key"] for g in self.search("枚举验收词", status="result")["groups"]}, {"44" * 16})

        # P0-3 (B2): 归档话题命中早期 failed 轮，但最新归档轮已 done 时，status='stopped' 不得误判，status='result' 应命中
        t_rec = "55" * 16
        write_topic(self.state, topic_id=t_rec, chat_id=CHAT, topic_number=110, harness_id="claude")
        write_job(self.state, "rec-1", chat_id=CHAT, topic_id=t_rec, job_id=301, status="failed",
                  user_text="归档恢复诊断词", final_text="首次失败")
        write_job(self.state, "rec-2", chat_id=CHAT, topic_id=t_rec, job_id=302, status="done",
                  user_text="再次运行", final_text="后续已恢复完成")
        for key in ("rec-1", "rec-2"):
            path = job_file(self.state, key)
            self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda _cur: True))
        store.flush_notes()
        with mock.patch.object(procfs, "filesystem", return_value="ext4"):
            folder = self.state / turn_index.DIR
            folder.mkdir(exist_ok=True)
            gen = turn_index.next_generation(folder)
            counts = turn_index.build(self.state, gen)
            turn_index._point(folder, gen, counts)
            self.assertEqual([g["topic_key"] for g in self.search("归档恢复诊断词", status="stopped")["groups"]], [])
            self.assertEqual([g["topic_key"] for g in self.search("归档恢复诊断词", status="result")["groups"]], [t_rec])

            # P0-3 (B7): status='stopped' 下精确结果全为 done 被筛空时，容错补召回仍需触发并命中 stopped 话题
            for i in range(6):
                tid = f"6{i}" * 16
                write_topic(self.state, topic_id=tid, chat_id=CHAT, topic_number=120 + i, harness_id="claude")
                write_job(self.state, f"dn-{i}", chat_id=CHAT, topic_id=tid, job_id=400 + i, status="done",
                          user_text="web_history_serach 常规巡检", final_text="完成")
            t_stop = "77" * 16
            write_topic(self.state, topic_id=t_stop, chat_id=CHAT, topic_number=130, harness_id="claude")
            write_job(self.state, "st-fz", chat_id=CHAT, topic_id=t_stop, job_id=450, status="failed",
                      user_text="排查 web_history_search 报错", final_text="停住")
            for key in [*(f"dn-{i}" for i in range(6)), "st-fz"]:
                path = job_file(self.state, key)
                self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda _cur: True))
            store.flush_notes()
            gen2 = turn_index.next_generation(folder)
            counts2 = turn_index.build(self.state, gen2)
            turn_index._point(folder, gen2, counts2)
            self.assertEqual([g["topic_key"] for g in self.search("web_history_serach", status="stopped")["groups"]], [t_stop])

    def test_r2_truncated_more_false_path_scrub_proxy_filter_and_ident_fuzzy(self):
        # P0-2 (B6) + P1-1 (B5) + P1-3 (B3): 摘录脱敏绝对路径、路径内/冒号标识符错字容错、排除私聊 proxy 话题
        tid_ok = "81" * 16
        self.topic(
            tid_ok, 201,
            ("检查脚本", "查看 /srv/work/team-a/covey/app/web/web_history_search.py 与 npm run build:selfhost 报错", None, 900),
        )
        tid_priv_proxy = "82" * 16
        self.topic(
            tid_priv_proxy, 202,
            ("代答私聊命中", "查看 web_history_search.py", None, 910),
            proxy={"contact": "c_priv"},
        )
        res_path = self.search("web_history_serach")
        self.assertEqual([g["topic_key"] for g in res_path["groups"]], [tid_ok])
        snip = res_path["groups"][0]["hits"][0]["snippet"]
        self.assertNotIn("/srv/work/", snip)
        self.assertNotIn("team-a", snip)
        self.assertIn("web_history_search.py", snip)
        res_colon = self.search("build:selfhsot")
        self.assertEqual([g["topic_key"] for g in res_colon["groups"]], [tid_ok])

        # P0-5 (B4): 归档扫描截断但实际总话题数不超过 limit 时，more 必须为 False、truncated 为 True，避免死循环翻页
        for i in range(3):
            tid = f"9{i}" * 16
            write_topic(self.state, topic_id=tid, chat_id=CHAT, topic_number=300 + i, harness_id="claude")
            write_job(self.state, f"tr-{i}", chat_id=CHAT, topic_id=tid, job_id=500 + i, status="done",
                      user_text="短词截断探针", final_text="记录")
            path = job_file(self.state, f"tr-{i}")
            self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda _cur: True))
        store.flush_notes()
        with mock.patch.object(procfs, "filesystem", return_value="ext4"):
            folder = self.state / turn_index.DIR
            folder.mkdir(exist_ok=True)
            gen = turn_index.next_generation(folder)
            counts = turn_index.build(self.state, gen)
            turn_index._point(folder, gen, counts)
            with mock.patch.object(hs, "SHORT_SCAN_ROWS", 2):
                got = self.search("短词", limit=10, offset=0)
            self.assertTrue(got["truncated"])
            self.assertFalse(got["more"])

    def test_light_group_mode_alignment_in_scope_and_layer_filters(self):
        gid = "grp111aa"
        sealed_lead = projects.lead_topic_id(CHAT, gid)
        write_json(projects.record_path(self.state, gid), {
            "id": gid,
            "mode": projects.MODE_GROUP,
            "name": "读书分组",
            "chat_id": CHAT,
            "lead_topic_id": "",
            "former_lead_topic_id": sealed_lead,
        })
        tid_grp = "g7" * 16
        self.topic(tid_grp, 401, ("轻分组阅读笔记", "好", None, 1000), project={"id": gid, "role": projects.MEMBER})
        self.topic(sealed_lead, None, ("封存旧负责人阅读笔记", "好", None, 1010), project={"id": gid, "role": projects.LEAD})
        # scope=<group_key> 聚焦轻分组内话题，且不带封存旧负责人
        self.assertEqual([g["topic_key"] for g in self.search("阅读笔记", project_key=gid)["groups"]], [tid_grp])
        # scope="butler" 不混入已归入轻分组的话题
        self.assertEqual([g["topic_key"] for g in self.search("阅读笔记", scope="butler")["groups"]], [])
        # layer="topic" 包含轻分组普通话题；layer="project" 与 "project_topic" 均不混入轻分组及其封存旧负责人
        self.assertEqual([g["topic_key"] for g in self.search("阅读笔记", layer="topic")["groups"]], [tid_grp])
        self.assertEqual([g["topic_key"] for g in self.search("阅读笔记", layer="project")["groups"]], [])
        self.assertEqual([g["topic_key"] for g in self.search("阅读笔记", layer="project_topic")["groups"]], [])

    def test_the_same_search_within_30_seconds_is_not_done_again(self):
        req = ask("sqlite 报错")
        with mock.patch.object(hs, "search", side_effect=lambda *a: {"total": len(hs._answers), "archive": hs.SEARCHED}) as search, \
                mock.patch.object(hs.time, "monotonic", return_value=1000.0) as clock:
            first = hs.answer(self.env, CHAT, SHOWN, req)
            self.assertIs(hs.answer(self.env, CHAT, SHOWN, ask("SQLITE  报错")), first)
            self.assertIsNot(hs.answer(self.env, CHAT, {}, req), first)  # Another scope.
            self.assertIsNot(hs.answer(self.env, CHAT, SHOWN, ask("sqlite 报错", limit=5)), first)
            clock.return_value = 1000.0 + hs.REUSE_SECONDS
            self.assertIsNot(hs.answer(self.env, CHAT, SHOWN, req), first)
        self.assertEqual(search.call_count, 4)
        self.assertLessEqual(len(hs._answers), hs.REUSE_KEPT)


class EdgeTest(Fixture, unittest.TestCase):
    def test_the_butlers_slots_stay_out_with_parallel_tracks_switched_off(self):
        self.topic("a1" * 16, 1, ("sqlite 报错", "好", None, 100))
        bmain = butler.butler_topic_id(CHAT)
        slot = butler_tracks._slots(CHAT)[1]
        write_job(self.state, "track-1", chat_id=CHAT, topic_id=slot, job_id=80, status="done", user_text="sqlite 报错",
                  final_text="sqlite 报错")
        for on in (True, False):
            with self.subTest(tracks=on), mock.patch.object(butler_tracks, "enabled", return_value=on):
                groups = self.search("sqlite 报错")["groups"]
                keys = [g["topic_key"] for g in groups]
                self.assertNotIn(slot, keys)  # Parallel track slot never leaks as its own topic key.
                self.assertEqual(set(keys), {bmain, "a1" * 16})
                bgrp = next(g for g in groups if g["topic_key"] == bmain)
                self.assertEqual(bgrp["kind"], "butler")
                # Filtering to regular topics keeps butler slots out cleanly.
                self.assertEqual([g["topic_key"] for g in self.search("sqlite 报错", layer="topic")["groups"]], ["a1" * 16])

    def test_a_groups_topic_without_its_topic_json_is_still_the_groups(self):
        write_job(self.state, "k-g", chat_id=GROUP, topic_id="e5" * 16, job_id=5, status="done", user_text="sqlite 报错",
                  final_text="好")
        [group] = self.search("sqlite 报错")["groups"]
        self.assertEqual((group["topic_key"], group["chat"], group["title"]), ("e5" * 16, "c_group00001", hs.UNTITLED))

    def test_a_record_without_a_sound_task_number_says_none_and_the_rest_stands(self):
        self.topic("a1" * 16, 1, ("sqlite 报错", "好", None, 100))
        for key, job in (("k-x", "x7"), ("k-zero", 0), ("k-arabic", "٣")):  # Newer than the topic's turn.
            write_job(self.state, key, chat_id=CHAT, topic_id="a1" * 16, job_id=job, status="done", user_text="旧记录 sqlite",
                      final_text="好")
        [group] = self.search("sqlite")["groups"]
        self.assertEqual((group["count"], sorted(hit["job_id"] for hit in group["hits"])), (4, ["", "", ""]))
        self.assertEqual([hit["job_id"] for hit in self.search("sqlite 报错")["groups"][0]["hits"]], ["1"])


class ArchivedTest(Fixture, unittest.TestCase):
    """Turns 按月归档 put away come from the 老对话全文索引; when it cannot answer, ``archive`` says why."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key != file_lock.LOCK_ROOT_ENV},
                              clear=True)
        env.start()
        self.addCleanup(env.stop)
        local = mock.patch.object(procfs, "filesystem", return_value="ext4")
        local.start()
        self.addCleanup(local.stop)
        self.addCleanup(turn_index._status.clear)
        self.addCleanup(turn_index._waiting.clear)

    def archive(self, *numbers):
        for number in numbers:
            path = job_file(self.state, f"k{number}")
            self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)),
                                                    lambda current: True))
        store.flush_notes()

    def index(self):
        folder = self.state / turn_index.DIR
        folder.mkdir(exist_ok=True)
        target = turn_index.next_generation(folder)
        turn_index._point(folder, target, turn_index.build(self.state, target))

    def test_archived_compact_anchor_recall_and_centered_snippet(self):
        tid = "f1" * 16
        body = "welcome to weblog " + "铺垫说明文字" * 40 + " 修复了 web_history_search 核心函数。"
        self.topic(tid, 61, ("问归档", body, None, 900))
        self.archive(1)
        self.index()
        # P1-3: separator-free query recalls archived underscore identifier via 3-char head/tail anchors
        res_compact = self.search("webhistorysearch")
        self.assertEqual([g["topic_key"] for g in res_compact["groups"]], [tid])
        # P1-3: snippet centers on the real compact match instead of an earlier "we" prefix
        res_hyph = self.search("web-history-search")
        self.assertEqual([g["topic_key"] for g in res_hyph["groups"]], [tid])
        snip = res_hyph["groups"][0]["hits"][0]["snippet"]
        self.assertIn("web_history_search", snip)

    def seed(self):
        self.topic("a1" * 16, 1, ("先看看 sqlite 的报错", "锁超时", None, 100), ("再查", "sqlite 报错还在", None, 200),
                   ("第三轮", "清单", None, 300))
        self.archive(1)

    def test_an_archived_turn_is_found_with_its_place_in_the_topic(self):
        self.seed()
        self.index()
        found = self.search("sqlite 报错")
        self.assertEqual((found["archive"], found["archive_note"], found["total"]), (hs.SEARCHED, "", 2))
        [group] = found["groups"]
        self.assertEqual([(hit["job_id"], hit["turn"], hit["archived"], hit["where"]) for hit in group["hits"]],
                         [("2", 2, False, "结果"), ("1", 1, True, "用户的话")])
        # Two characters only: every archived turn read, still found; once, not from jobs/ and the index both.
        self.assertEqual(self.search("报错")["total"], 2)
        self.assertEqual(self.search("清单")["total"], 1)

    def test_an_archived_checkpoint_s_dict_is_shown_as_its_values(self):
        gist = {"essence": "修网页搜索摘录", "goal": "摘录里不见花括号", "related": ["T12"]}
        self.topic("a1" * 16, 1, ("修一下", "改好了", {"topic_gist": gist}, 100), ("再看", "好", None, 200))
        self.archive(1)
        self.index()
        found = self.search("摘录 花括号")
        self.assertEqual(found["archive"], hs.SEARCHED)
        [hit] = found["groups"][0]["hits"]
        self.assertEqual((hit["archived"], hit["where"], hit["snippet"]),
                         (True, "检查点话题要点", "修网页搜索摘录 · 摘录里不见花括号 · T12"))
        self.assertEqual(self.search("essence")["total"], 0)

    def test_numbers_only_ask_the_index_for_each_of_them(self):
        # T1234's turns need hold only the other number: 56 in the first, 5 in both.
        self.topic("a1" * 16, 1234, ("看 56 号机", "好", None, 100), ("看 5 号机", "好", None, 200), ("别的", "好", None, 300))
        hot = (self.search("1234 56")["total"], self.search("1234 5")["total"])
        self.archive(1, 2)
        self.index()
        found = self.search("1234 56")
        self.assertEqual((found["archive"], found["total"], hot), (hs.SEARCHED, 1, (1, 2)))
        self.assertTrue(found["groups"][0]["hits"][0]["archived"])
        self.assertEqual(self.search("1234 5")["total"], 2)
        self.assertEqual(hs.needles(hs.terms_of("1234 56")), ["1234", "56"])
        self.assertEqual(hs.needles(hs.terms_of("1234 sqlite 报错")), ["sqlite"])

    def test_an_answer_while_the_index_is_built_is_not_kept(self):
        self.topic("a1" * 16, 1, ("sqlite 报错", "好", None, 100), ("sqlite", "又报错", None, 200))
        self.archive(1)
        keeper = turn_index.Keeper(self.state, lambda line: None)
        keeper.say("本机的老对话全文索引还在建，建好前只搜近期的轮次", waiting=True)
        req = ask("sqlite")
        self.assertEqual((hs.answer(self.env, CHAT, SHOWN, req)["archive"], len(hs._answers)), (hs.BUILDING, 0))
        keeper.say("")
        self.index()
        found = hs.answer(self.env, CHAT, SHOWN, req)
        self.assertEqual((found["archive"], found["total"]), (hs.SEARCHED, 2))
        self.assertIs(hs.answer(self.env, CHAT, SHOWN, req), found)  # A whole answer is kept as before.

    def test_a_needle_sqlite_cannot_take_is_said_not_raised(self):
        self.topic("a1" * 16, 1, ("sqlite 报错", "好", None, 100))
        self.archive(1)
        self.index()
        older = turn_index.older(self.state, ["\ud800\ud800\ud800"], {CHAT})
        self.assertEqual((older.turns, older.missing), ((), "要搜的词里有不完整的字，老对话全文索引这次没搜"))

    def test_being_built_not_here_or_nothing_archived(self):
        self.topic("a1" * 16, 1, ("sqlite 报错", "好", None, 100), ("sqlite", "又报错", None, 200))
        self.assertEqual(self.search("sqlite")["archive"], hs.NONE)
        self.archive(1)
        found = self.search("sqlite")  # No Keeper has said anything: it is not kept here.
        self.assertEqual((found["archive"], found["archive_note"], found["total"]), (hs.UNAVAILABLE, "本机的老对话全文索引还没建好", 1))
        keeper = turn_index.Keeper(self.state, lambda line: None)
        keeper.say("本机的老对话全文索引还在建，建好前只搜近期的轮次", waiting=True)
        found = self.search("sqlite")
        self.assertEqual((found["archive"], found["archive_note"]), (hs.BUILDING, "本机的老对话全文索引还在建，建好前只搜近期的轮次"))
        self.assertEqual(turn_index.status(self.state), "本机的老对话全文索引还在建，建好前只搜近期的轮次")
        keeper.say("没有 trigram")
        self.assertEqual(self.search("sqlite")["archive"], hs.UNAVAILABLE)
        from covey.core import local_paths
        with mock.patch.object(procfs, "filesystem", return_value="nfs4"), \
                mock.patch.object(local_paths, "core_cache_dir", side_effect=OSError("no local cache")):
            found = self.search("sqlite")
        self.assertEqual(found["archive"], hs.UNAVAILABLE)
        self.assertIn("状态目录在网络盘（nfs4）上", found["archive_note"])
        self.assertEqual(found["total"], 1)  # The turn in jobs/ is still found.


class OpTest(WebCase):
    def wait_for(self, check, seconds=3.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.02)
        return check()

    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda uid: True
        self.web.contract = web_sync.CONTRACT_VERSION
        self.addCleanup(hs._answers.clear)
        self.addCleanup(butler_search._checkpoints.clear)
        self.seq = 0
        self.sync.inbox_once()
        write_topic(self.state, topic_id="a1" * 16, chat_id=WEB_CHAT, topic_number=7, harness_id="claude")
        write_job(self.state, "k-a1", topic_id="a1" * 16, chat_id=WEB_CHAT, job_id=7, status="done",
                  user_text="sqlite 报错怎么办", final_text="换 WAL")

    def run_op(self, payload, **row):
        self.seq += 1
        op = {"seq": self.seq, "op_id": f"hs-{self.seq}", "kind": "history_search", "payload": payload, **row}
        before = len(self.web.acks)
        self.sync.do_op(op, time.time())
        self.assertGreater(len(self.web.acks), before)
        return self.web.acks[-1]

    def test_the_answer_rides_the_ack_in_its_own_lane(self):
        got = self.run_op({"query": "sqlite 报错"})
        self.assertEqual((got["state"], got["message"], got["kind"]), ("done", "找到 1 轮（1 个话题）", "history_search"))
        self.assertEqual([group["number"] for group in got["data"]["groups"]], [7])
        self.assertEqual(self.run_op({"query": "没有这个词"})["message"], "更早的对话里没有找到")
        self.assertEqual(self.sync.lane_of({"kind": "history_search"}), "history-search")
        self.assertEqual(app_web.PLUGIN_LANE_CONCURRENCY["history-search"], 2)
        self.assertTrue(self.sync.is_memory_only_ledger_op({"kind": "history_search"}))
        self.assertIn("history_search", web_sync.KINDS)
        # No item is pushed for it, and the query is in no log line.
        self.assertFalse([line for line in self.logs if "sqlite" in line])

    def test_what_is_refused(self):
        got = self.run_op({"query": "sqlite"}, topic_key="a1" * 16)
        self.assertEqual((got["state"], got["message"]), ("failed", "history_search 不带 topic_key 和 project_key（专项写在 payload 的 project_key）"))
        self.assertEqual(self.run_op({"query": "T7"})["message"], "搜更早的对话至少要带一个不是 T 号的词（只写 T 号的直接按号找）")
        # Single-character word succeeds over the op lane.
        single = self.run_op({"query": "换"})
        self.assertEqual((single["state"], single["message"]), ("done", "找到 1 轮（1 个话题）"))
        self.runtime.access.is_owner = lambda uid: False
        self.assertEqual(self.run_op({"query": "sqlite"})["message"], "只有机器人的使用者能搜更早的对话")

    def test_a_search_whose_ack_did_not_arrive_does_not_hold_the_inbox(self):
        def settled():
            return self.wait_for(lambda: not self.sync.op_lanes.lanes)

        self.web.skips = True
        lost = {"seq": 50, "op_id": "hs-lost", "kind": "history_search", "payload": {"query": "sqlite"}}
        self.web.outbox.append(lost)
        with mock.patch.object(self.sync, "ack", return_value=False):  # Its ack does not arrive.
            self.sync.inbox_once()
            self.assertTrue(settled())
        ledger = self.sync.ledger
        self.assertEqual(ledger.after(), 49)
        # Handed out again while the page still gives it: acknowledged from the ledger, as failed (the page searches again).
        self.sync.inbox_once()
        self.assertEqual([(e["op_id"], e["state"]) for e in self.web.acks if e["op_id"] == "hs-lost"], [("hs-lost", "failed")])
        self.assertEqual(ledger.after(), 50)

        # Its ack lost again, then the page gives it no more (15 seconds on, workbench.history-search.ts INBOX_FRESH).
        gone = {"seq": 51, "op_id": "hs-gone", "kind": "history_search", "payload": {"query": "sqlite 报错"}}
        self.web.outbox.append(gone)
        with mock.patch.object(self.sync, "ack", return_value=False):
            self.sync.inbox_once()
            self.assertTrue(settled())
        self.assertEqual(ledger.after(), 50)
        gone["state"] = "failed"
        self.web.outbox.append({"seq": 52, "op_id": "hs-next", "kind": "history_search", "payload": {"query": "报错"}})
        self.sync.inbox_once()
        self.assertTrue(settled())
        self.assertEqual(ledger.after(), 52)  # Not held below 51 for good.
        self.assertTrue(ledger.get("hs-gone")["acked"])
        self.assertEqual([e["op_id"] for e in self.web.acks if e["op_id"] in ("hs-gone", "hs-next")], ["hs-next"])
        self.assertTrue([line for line in self.logs if "1 searches whose results did not reach the page" in line])

    def test_a_search_still_being_done_is_not_let_go(self):
        self.web.skips = True
        self.web.outbox.append({"seq": 60, "op_id": "hs-busy", "kind": "history_search", "payload": {"query": "sqlite"}})
        with mock.patch.object(self.sync, "do_op"):  # Handed to its lane and not done yet: named in ``skip``.
            self.sync.inbox_once()
            self.assertTrue(self.wait_for(lambda: not self.sync.op_lanes.lanes))
        self.sync.inbox_once()
        self.sync.inbox_once()
        self.assertEqual(self.sync.ledger.after(), 59)
        self.assertFalse(self.sync.ledger.get("hs-busy")["acked"])

    def test_an_answer_whose_ack_did_not_arrive_is_searched_again_by_the_page(self):
        self.sync.inbox_once()
        self.sync.ledger.take("hs-late", 41, persist=False)
        self.sync.ledger.finish("hs-late", "done", "找到 1 轮（1 个话题）")
        self.web.outbox.append({"seq": 41, "op_id": "hs-late", "kind": "history_search", "payload": {"query": "sqlite"}})
        self.sync.inbox_once()
        late = [entry for entry in self.web.acks if entry["op_id"] == "hs-late"]
        self.assertEqual([(entry["state"], entry["message"]) for entry in late], [("failed", "刚才送搜索结果时网络断了一下，请再搜一次")])


class ThreadsTest(unittest.TestCase):
    def test_a_keeper_that_waits_says_so_and_one_ready_does_not(self):
        state = state_dir(self)
        self.addCleanup(turn_index._status.clear)
        self.addCleanup(turn_index._waiting.clear)
        keeper = turn_index.Keeper(state, lambda line: None)
        keeper.say("本机的老对话全文索引正由另一个 Bridge 进程维护", waiting=True)
        self.assertIn(str(state), turn_index._waiting)
        keeper.say("")
        self.assertNotIn(str(state), turn_index._waiting)
        self.assertEqual(turn_index.status(state), "")


class RoundThreeRegressionTest(Fixture, unittest.TestCase):
    def test_no_paths_covers_home_file_uri_windows_and_turn_index_workspace(self):
        from covey.core.text import no_paths

        self.assertEqual(no_paths("~/work/demo/secret.md"), "secret.md")
        self.assertEqual(no_paths("file:///srv/work/demo/secret.md"), "secret.md")
        self.assertEqual(no_paths("file://localhost/srv/work/b.py"), "b.py")
        self.assertEqual(no_paths(r"C:\Work\demo\report.md"), "report.md")
        self.assertEqual(no_paths("C:/Work/demo/out.txt"), "out.txt")
        self.assertEqual(no_paths("查看 `/srv/work/demo/a.py` 与 path=/srv/work/demo/b.py"), "查看 `a.py` 与 path=b.py")
        self.assertEqual(no_paths("https://example.com/a/b/c.html 与 ./install"), "https://example.com/a/b/c.html 与 ./install")
        ws_words = turn_index.words({"workspace_name": "/srv/work/demo/covey-repo", "final_text": "完成"}, {})
        self.assertIn(("仓库", "covey-repo", True), ws_words)
        for bare in ("/", "~/", r"C:\\"):
            bare_words = turn_index.words({"workspace_name": bare, "final_text": "完成"}, {})
            self.assertFalse(any(w == "仓库" for w, _, _ in bare_words), bare)

    def test_projects_off_hides_sealed_leads_and_treats_members_as_ordinary(self):
        lead = projects.lead_topic_id(CHAT, PID)
        tid_member = "f2" * 16
        write_json(projects.record_path(self.state, PID), {"name": "数据库专项", "chat_id": CHAT, "lead_topic_id": lead})
        self.topic(lead, None, ("负责人记录 停用专项验收词", "好", None, 700), project={"id": PID, "role": projects.LEAD})
        self.topic(tid_member, 62, ("成员记录 停用专项验收词", "好", None, 710), project={"id": PID, "role": projects.MEMBER})
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            all_res = self.search("停用专项验收词")
            self.assertEqual([(g["topic_key"], g["kind"], g["project_key"]) for g in all_res["groups"]],
                             [(tid_member, "topic", None)])
            self.assertEqual(self.search("停用专项验收词", layer="project")["groups"], [])
            self.assertEqual(self.search("停用专项验收词", layer="project_topic")["groups"], [])
            self.assertEqual([g["topic_key"] for g in self.search("停用专项验收词", layer="topic")["groups"]], [tid_member])
            self.assertEqual(self.search("停用专项验收词", project_key=PID)["groups"], [])


if __name__ == "__main__":
    unittest.main()
