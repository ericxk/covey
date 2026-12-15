"""core/health_scan.py and scripts/daily_health_scan.py: the daily health scan reads only metadata and keeps nothing
private, the circuit breaker opens on a pause or a rollback, and the cooldown and the guard rails decide which bugs are
proposed and which are fixed without asking."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from covey.core import health_scan as hs

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("daily_health_scan_script", REPO / "scripts" / "daily_health_scan.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

NOW = time.time()
HOUR = 3600
# What the owner and the model wrote: none of it may leave the scan. Built at run time so no real-looking id sits here.
SECRETS = ("让我看看工资表-PROMPT-7f3a", "最终回复里的私密结论-FINAL-9c2e", "用户原话-USER-41b0", "润色后的回复-POLISHED-55d1")
OPEN_ID = "ou_" + "0123456789abcdef" * 2
CHAT_ID = "oc_" + "fedcba9876543210" * 2
MESSAGE_ID = "om_x100b" + "a1b2c3d4" * 3
API_KEY = "sk-" + "Zq9" * 12


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(seconds: float) -> str:
    return "[" + dt.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="milliseconds") + "]"


class Recorder(dict):
    """A job record that notes which fields were read."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.read = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)


def record(job_id, status="done", updated=NOW - HOUR, **fields):
    return {"job_id": job_id, "key": f"k{job_id}", "status": status, "updated_at": iso(updated), "topic_id": "t" * 64,
            "harness_id": "claude", "model": "opus", "elapsed_seconds": 90, "chat_id": CHAT_ID, "sender_id": OPEN_ID,
            "card_message_id": MESSAGE_ID, "prompt_text": SECRETS[0], "final_text": SECRETS[1], "user_text": SECRETS[2],
            "polished_final_text": SECRETS[3], "workdir": "/home/user/work/private-project",
            "latency_ms": {"queue_ms": 50, "prepare_ms": 3000, "first_output_ms": 12000, "delivery_ms": 800},
            **fields}


class StateCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.state = self.root / "state"
        self.home = self.root
        (self.state / "jobs").mkdir(parents=True)

    def job(self, name, raw, mtime=None):
        path = self.state / "jobs" / name
        path.write_text(json.dumps(raw, ensure_ascii=False))
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def index(self, entries, journal_lines=(), noted_after=()):
        """jobs/.index with ``entries`` ({name: updated_at}) and a journal whose lines after the index's position are
        ``noted_after``."""
        journal = self.state / "jobs" / ".journal"
        head = "".join(f"{line}\n" for line in journal_lines)
        journal.write_text(head + "".join(f"{line}\n" for line in noted_after))
        position = [os.stat(journal).st_ino, len(head.encode())]
        index = {"saved_at": NOW, "journal": position, "indexed": ["status"],
                 "entries": {name: [1, {"status": "done", "updated_at": at}] for name, at in entries.items()}}
        (self.state / "jobs" / ".index").write_text(json.dumps(index))

    def scan(self, **kw):
        return hs.scan(hs.Places(state_dir=self.state, data_home=self.home), now=NOW, **kw)


class RedactTest(unittest.TestCase):
    def test_paths_keep_a_module_or_a_file_name_and_drop_folders(self):
        self.assertEqual(hs.redact("open /home/user/work/private-project failed"), "open <路径> failed")
        self.assertEqual(hs.redact("at /home/user/notes/plan.md"), "at …/plan.md")
        self.assertEqual(hs.redact('File "/usr/lib/python3/site-packages/lark_oapi/ws/client.py"'),
                         'File "lark_oapi/ws/client.py"')
        self.assertEqual(hs.redact("/opt/x/releases/abc12345/covey/core/jobs.py:12"), "covey/core/jobs.py:12")
        self.assertEqual(hs.redact("read ~/.ssh/config"), "read <路径>")
        self.assertEqual(hs.redact("op=PUT /open-apis/im/v1/messages"), "op=PUT /open-apis/im/v1/messages")
        self.assertEqual(hs.redact("covey/core/jobs.py:12 and 3/4 done"), "covey/core/jobs.py:12 and 3/4 done")

    def test_ids_mail_links_keys_and_addresses_are_taken_out(self):
        raw = (f"user {OPEN_ID} in {CHAT_ID} msg {MESSAGE_ID} app cli_{'a1b2c3d4' * 2} mail alice@example.com "
               f"see https://bob:pw@example.com/path/x?token=abc123&id=9 then http://example.org/doc "
               f"Authorization: Bearer {'q' * 30} password=hunter2 app_secret: s3cr3tValue key {API_KEY} "
               f"from 203.0.113.7 and 2001:db8::1 blob {'A1b2' * 10}")
        out = hs.redact(raw)
        for gone in (OPEN_ID, CHAT_ID, MESSAGE_ID, "a1b2c3d4", "alice@", "bob:pw", "token=abc123", "hunter2",
                     "s3cr3tValue", API_KEY, "q" * 30, "203.0.113.7", "2001:db8::1", "A1b2" * 10):
            self.assertNotIn(gone, out)
        self.assertIn("https://example.com/path/x?…", out)
        self.assertIn("http://example.org/doc", out)  # A link without a query stays.
        self.assertIn("ou_…", out)
        self.assertIn("<邮箱>", out)

    def test_a_query_after_a_link_cut_before_its_scheme_goes_too(self):
        self.assertEqual(hs.redact('n/client/helpdesk/open?id=6626260912531570952", "x"'), 'n/client/helpdesk/open?…", "x"')

    def test_one_error_with_other_numbers_ids_and_quoted_words_is_one_signature(self):
        one = hs.signature("web sync push failed (1): WebError: http 502 key=answer-0b5755cab5 at 0x7f3a2c1e5d90 'a'")
        two = hs.signature("web sync push failed (3): WebError: http 500 key=answer-99aa77bb66 at 0x7f00aa11bb22 'bcd'")
        self.assertEqual(one, two)

    def test_clean_cuts_with_an_ellipsis(self):
        self.assertEqual(hs.clean("x" * 500, 10), "x" * 9 + "…")


class JobsTest(StateCase):
    def test_job_of_reads_only_its_metadata_fields(self):
        raw = Recorder(record(1, fact_check={"files": {"unfound": ["a.py"]}, "commits": {"unknown": []},
                                             "tests": {"claimed": True, "ran": False}}))
        job = hs.job_of(raw)
        self.assertEqual(job.fact, (1, 0, True))
        self.assertLessEqual(raw.read, set(hs.WANTED))
        self.assertFalse(raw.read & {"prompt_text", "final_text", "user_text", "polished_final_text", "workdir"})

    def test_the_index_and_the_journal_find_the_records_changed_in_the_window(self):
        self.job("old.json", record(1, updated=NOW - 30 * HOUR))
        self.job("new.json", record(2, status="failed", failure_code="storage_failed"))
        self.job("late.json", record(3))  # Written after the index was saved: only the journal names it.
        self.index({"old.json": iso(NOW - 30 * HOUR), "new.json": iso(NOW - HOUR)}, ["old.json"], ["late.json"])
        jobs, how, bad = hs.read_jobs(self.state / "jobs", NOW - 24 * HOUR, hs.Reads(10))
        self.assertEqual((sorted(job.job_id for job in jobs), how, bad), ([2, 3], "index", 0))

    def test_without_a_usable_index_each_file_s_mtime_says(self):
        self.job("old.json", record(1, updated=NOW - 30 * HOUR), mtime=NOW - 30 * HOUR)
        self.job("new.json", record(2))
        for broken in ("none", "relist", "replaced journal"):
            with self.subTest(broken):
                if broken == "relist":
                    self.index({"old.json": iso(NOW - 30 * HOUR)}, (), ["!", "new.json"])
                if broken == "replaced journal":
                    self.index({"old.json": iso(NOW - 30 * HOUR)})
                    index = json.loads((self.state / "jobs" / ".index").read_text())
                    index["journal"][0] += 1
                    (self.state / "jobs" / ".index").write_text(json.dumps(index))
                jobs, how, _ = hs.read_jobs(self.state / "jobs", NOW - 24 * HOUR, hs.Reads(10))
                self.assertEqual(([job.job_id for job in jobs], how), ([2], "mtime"))

    def test_what_went_wrong_by_kind_and_external_causes_are_not_bugs(self):
        rows = [record(1, status="failed", failure_code="server_fault"), record(2, status="failed", failure_code="timeout"),
                record(3, status="interrupted", interrupted_by="restart"), record(4, status="cancelled"),
                record(5, status="failed", failure_code="storage_failed"), record(6, status="interrupted"),
                record(7, latency_ms={"first_output_ms": 400_000, "delivery_ms": 90_000})]
        for row in rows:
            self.job(f"{row['job_id']}.json", row)
        report = self.scan()
        jobs = report["jobs"]
        self.assertEqual(jobs["wrong"], {"failed": 2, "timeout": 1, "interrupted": 1, "restart": 1})
        self.assertEqual(jobs["external"], 1)
        self.assertEqual(jobs["slow"]["by_stage"], {"first_output_ms": 1, "delivery_ms": 1})
        bugs = {bug["key"]: bug for bug in hs.bug_candidates(report)}
        self.assertNotIn("job-server_fault", bugs)
        self.assertTrue(bugs["job-storage_failed"]["hard"])
        self.assertFalse(bugs["job-timeout"]["hard"])
        self.assertEqual(bugs["slow-first_output_ms"]["evidence"], "#7")

    def test_nothing_the_owner_or_the_model_wrote_leaves_the_scan(self):
        self.job("1.json", record(1, status="failed", failure_code="output_missing",
                                  status_message=f"失败：{SECRETS[0]}"))
        self.job("2.json", record(2, fact_check={"files": {"unfound": [SECRETS[1]]}, "commits": {"unknown": []},
                                                 "tests": {}}))
        (self.state / "bridge.log").write_text(
            f"{stamp(NOW - 60)} delivery failed to {CHAT_ID} for {OPEN_ID} token={API_KEY} "
            f"at /home/user/work/private-project/a.txt mail alice@example.com\n")
        out = json.dumps(hs.briefing(self.scan(), now=NOW), ensure_ascii=False)
        for secret in (*SECRETS, OPEN_ID, CHAT_ID, MESSAGE_ID, API_KEY, "private-project", "alice@", "/home/"):
            self.assertNotIn(secret, out)


class LogTest(StateCase):
    def write_log(self, lines, name="bridge.log", mtime=None):
        path = self.state / name
        path.write_text("".join(line + "\n" for line in lines))
        if mtime is not None:
            os.utime(path, (mtime, mtime))

    def test_errors_are_counted_by_signature_with_short_stacks(self):
        self.write_log([
            f"{stamp(NOW - 30 * HOUR)} web sync push failed (1): WebError: http 502",  # Before the window.
            f"{stamp(NOW - 600)} web sync push failed (1): WebError: http 502",
            f"{stamp(NOW - 500)} web sync push failed (2): WebError: http 500",
            f"{stamp(NOW - 400)} feishu calls op=card_put n=8 errors=0 ms_p50=433",
            f"{stamp(NOW - 400)} app setup slash ok=True synced=0 deleted=0 error=-",
            f"{stamp(NOW - 300)} slow 读文件 jobs/x.json: 2.5 s so far, at covey/core/file_cache.py:147",
            f"{stamp(NOW - 200)} worker crashed",
            "Traceback (most recent call last):",
            '  File "/opt/x/releases/abc/covey/app/turns/worker.py", line 120, in run',
            "    self.settle()",
            '  File "/opt/x/releases/abc/covey/core/jobs.py", line 88, in settle',
            "    raise KeyError(key)",
            "KeyError: 'answer-0b5755cab5' in /home/user/secret/x.json",
            "rejected illegal job transition key=answer-0b5755cab5be3e73 continued->failed; reverted=['status']",
            "Task exception was never retrieved",
            "future: <Task finished name='Task-4' coro=<Client._receive_message_loop()>>",
            "Traceback (most recent call last):",
            '  File "/usr/lib/python3/site-packages/websockets/asyncio/connection.py", line 322, in recv',
            "    raise self.protocol.close_exc from self.recv_exc",
            "websockets.exceptions.ConnectionClosedOK: sent 1000 (OK); then received 1000 (OK)",
            "[Lark] [2026-12-14 23:20:19,489] [ERROR] receive message loop exit, err: sent 1000 (OK)",
        ])
        self.write_log([f"{stamp(NOW - 40 * HOUR)} old failed thing"], name="bridge.log.1", mtime=NOW - 40 * HOUR)
        log = self.scan()["log"]
        self.assertEqual(log["files"], ["bridge.log"])
        rows = {row["signature"].split(" ")[0]: row for row in log["errors"]}
        self.assertEqual(rows["web"]["count"], 2)
        self.assertNotIn("feishu", rows)
        self.assertNotIn("app", rows)
        self.assertNotIn("Task", rows)
        self.assertNotIn("future:", rows)
        crash = rows["KeyError:"]
        self.assertEqual(crash["stack"], ["covey/app/turns/worker.py:120 run", "covey/core/jobs.py:88 settle"])
        self.assertTrue(crash["own_code"])
        self.assertNotIn("/home/", crash["sample"])
        self.assertTrue(rows["rejected"]["own_code"])
        self.assertTrue(rows["websockets.exceptions.ConnectionClosedOK:"]["library"])
        self.assertTrue(rows["[Lark]"]["library"])
        self.assertEqual(log["slow_io"], {"count": 1, "by_op": {"读文件": {"count": 1, "max_s": 2.5}}})
        bugs = {bug["key"]: bug for bug in hs.bug_candidates(self.scan())}
        self.assertEqual(bugs["log-library"]["count"], 2)
        self.assertEqual(sum(1 for bug in bugs.values() if bug["hard"]), 2)


class AutoReleaseTest(StateCase):
    def setUp(self):
        super().setUp()
        (self.home / "auto-release").mkdir()

    def rollback_run(self, started: float, at: float, code=0):
        name = dt.datetime.fromtimestamp(started).strftime("%Y%m%d-%H%M%S") + "-4242-autorelease"
        folder = self.home / "deploy-runs" / name
        folder.mkdir(parents=True)
        (folder / "rollback.log").write_text(f"$ install upgrade --allow-rollback /home/user/x\nexit={code}\n")
        os.utime(folder / "rollback.log", (at, at))

    def test_nothing_paused_nothing_rolled_back_keeps_it_closed(self):
        self.rollback_run(NOW - 40 * HOUR, NOW - 40 * HOUR)
        report = self.scan()
        self.assertEqual(hs.circuit_breaker(report), {"paused": False, "reasons": []})

    def test_a_pause_opens_the_breaker_with_its_reason(self):
        (self.home / "auto-release" / "paused.json").write_text(json.dumps(
            {"at": "2026-12-15T10:00:00+0800", "reason": f"部署后没通过，日志在 /home/user/runs/x，找 {OPEN_ID}"}))
        breaker = hs.circuit_breaker(self.scan())
        self.assertTrue(breaker["paused"])
        self.assertIn("部署后没通过", breaker["reasons"][0])
        self.assertNotIn(OPEN_ID, breaker["reasons"][0])
        self.assertNotIn("/home/", breaker["reasons"][0])

    def test_a_rollback_in_the_window_opens_it(self):
        self.rollback_run(NOW - 3 * HOUR, NOW - 2 * HOUR, code=1)
        report = self.scan()
        self.assertEqual(report["auto_release"]["rollbacks"][0]["ok"], False)
        breaker = hs.circuit_breaker(report)
        self.assertTrue(breaker["paused"])
        self.assertIn("回滚也没成功", breaker["reasons"][0])

    def test_the_round_under_way_rolling_back_opens_it(self):
        (self.home / "auto-release" / "current.json").write_text(json.dumps(
            {"state": "running", "steps": [{"key": "rollback", "label": "回滚到部署前的版本", "state": "doing",
                                            "started_at": NOW - 60}]}))
        self.assertTrue(hs.circuit_breaker(self.scan())["paused"])

    def test_an_open_breaker_fixes_nothing(self):
        bugs = [{"key": "a", "title": "x", "hard": True, "evidence": "", "stack": [], "count": 1}]
        planned = hs.plan_auto_fix(bugs, {"paused": True, "reasons": ["r"]})
        self.assertEqual((planned[0]["auto_fix"], planned[0]["why_not"]), (False, "上线熔断中，自动修暂停"))


class MemoryGuardTest(StateCase):
    def test_events_in_the_window_by_rule_without_command_lines(self):
        folder = self.home / "bridge-services" / "memory-guard"
        folder.mkdir(parents=True)
        events = [{"time": iso(NOW - 30 * HOUR), "kind": "kill", "rule": "search_rss", "comm": "rg", "rss_mib": 9000},
                  {"time": iso(NOW - HOUR), "kind": "kill", "rule": "search_rss", "comm": "rg", "rss_mib": "8800",
                   "cmd": f"rg {API_KEY} /home/user/secret", "capture": "/home/user/captures/x.json"},
                  {"time": iso(NOW - HOUR), "kind": "alert", "rule": "big_process", "comm": "python3", "rss_mib": 65657}]
        (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events) + "not json\n")
        report = self.scan()
        guard = report["memory_guard"]
        self.assertEqual((guard["events"], guard["kills"]), (2, 1))
        self.assertEqual(guard["by_rule"][0]["max_rss_mib"] + guard["by_rule"][1]["max_rss_mib"], 8800 + 65657)
        self.assertNotIn(API_KEY, json.dumps(guard))
        self.assertNotIn("/home/", json.dumps(guard))
        self.assertIn("memory-guard-kill", {bug["key"] for bug in hs.bug_candidates(report)})


class CooldownTest(StateCase):
    def write_cooldown(self, items, version=1):
        folder = self.state / hs.BRIEFINGS
        folder.mkdir(exist_ok=True)
        (folder / hs.COOLDOWN).write_text(json.dumps({"version": version, "items": items}, ensure_ascii=False))
        return hs.load_cooldown(folder / hs.COOLDOWN)

    def test_fingerprints_ignore_counts_case_and_punctuation(self):
        self.assertEqual(hs.fingerprint("任务失败（storage_failed）3 次"), hs.fingerprint("任务失败 storage_failed，12 次"))
        self.assertNotEqual(hs.fingerprint("任务失败（storage_failed）"), hs.fingerprint("任务超时（timeout）"))
        self.assertEqual(hs.stable_key("feature", "网页加日报入口"), hs.stable_key("feature", "网页加日报入口！"))

    def test_load_keeps_good_items_and_says_what_it_left_out(self):
        items, notes = self.write_cooldown({
            "a": {"title": "A", "status": "skipped", "updated_at": iso(NOW - HOUR), "expires_at": iso(NOW + HOUR),
                  "briefing_id": "2026-12-15"},
            "b": {"title": "B", "status": "approved", "updated_at": NOW - HOUR},
            "c": {"title": "C", "status": "maybe", "updated_at": iso(NOW)},
            "d": "not an item"})
        self.assertEqual([item.key for item in items], ["a", "b"])
        self.assertEqual(items[1].expires_at, NOW - HOUR + hs.COOLDOWN_DAYS * 86400)
        self.assertEqual(len(notes), 1)
        self.assertEqual(self.write_cooldown({}, version=2), ((), ["cooldown.json 不是第 1 版的格式"]))
        self.assertEqual(hs.load_cooldown(self.root / "missing.json"), ((), []))

    def test_a_cooling_proposal_is_matched_by_key_or_title_until_it_expires(self):
        items, _ = self.write_cooldown({
            "job-storage_failed": {"title": "x", "status": "skipped", "updated_at": iso(NOW - HOUR)},
            "old": {"title": "任务超时（timeout）2 次", "status": "skipped", "updated_at": iso(NOW - 20 * 86400)},
            "renamed": {"title": "内存看门狗杀了 3 次进程（search_rss）", "status": "approved",
                        "updated_at": iso(NOW - HOUR)}})
        self.assertEqual(hs.cooling(items, "job-storage_failed", "任务失败", NOW).status, "skipped")
        self.assertIsNone(hs.cooling(items, "job-timeout", "任务超时（timeout）5 次", NOW))
        self.assertEqual(hs.cooling(items, "memory-guard-kill", "内存看门狗杀了 9 次进程（search_rss）", NOW).key, "renamed")

    def test_the_briefing_leaves_out_cooling_bugs_and_says_what_became_of_yesterday(self):
        self.job("1.json", record(1, status="failed", failure_code="storage_failed"))
        self.job("2.json", record(2, status="failed", failure_code="protocol_error"))
        items, _ = self.write_cooldown({
            "job-storage_failed": {"title": "x", "status": "skipped", "updated_at": iso(NOW - HOUR)},
            "feature-a": {"title": "A", "status": "approved", "updated_at": iso(NOW - HOUR)}})
        previous = {"today_features": [{"key": "feature-a", "title": "A"}, {"key": "feature-b", "title": "B"}],
                    "today_bugs": [{"key": "job-storage_failed", "title": "x"}]}
        out = hs.briefing(self.scan(), items, previous, NOW)
        self.assertEqual([bug["key"] for bug in out["today_bugs"]], ["job-protocol_error"])
        self.assertEqual(out["cooled"][0]["key"], "job-storage_failed")
        self.assertEqual(out["yesterday"], {
            "features": [{"key": "feature-a", "title": "A", "status": "approved"},
                         {"key": "feature-b", "title": "B", "status": "pending"}],
            "bugs": [{"key": "job-storage_failed", "title": "x", "status": "skipped"}]})
        self.assertEqual(set(out) >= {"date", "circuit_breaker", "yesterday", "today_bugs", "today_features",
                                      "fleet_note"}, True)

    def test_no_go_areas(self):
        self.assertEqual(hs.no_go("改了 app/access.py 的 admit"), "权限")
        self.assertEqual(hs.no_go("maintenance 删除旧记录失败"), "删除")
        self.assertEqual(hs.no_go("delivery failed category=network"), "对外发消息")
        self.assertEqual(hs.no_go("网页三栏布局错位"), "页面布局")
        self.assertEqual(hs.no_go("KeyError in covey/core/jobs.py settle"), "")

    def test_at_most_two_hard_bugs_a_day_outside_the_no_go_areas(self):
        def bug(key, hard=True, title="KeyError in settle", stack=()):
            return {"key": key, "title": title, "hard": hard, "evidence": "send 了一条", "stack": list(stack), "count": 1}
        bugs = [bug("a"), bug("b", title="delivery failed"), bug("c", stack=["covey/app/access.py:3 admit"]),
                bug("d"), bug("e"), bug("f", hard=False)]
        planned = {row["key"]: row for row in hs.plan_auto_fix(bugs, {"paused": False, "reasons": []})}
        self.assertEqual([key for key, row in planned.items() if row["auto_fix"]], ["a", "d"])
        self.assertEqual(planned["b"]["why_not"], "涉及对外发消息，交给你定")
        self.assertEqual(planned["c"]["why_not"], "涉及权限，交给你定")
        self.assertEqual(planned["e"]["why_not"], "今天自动修已满 2 个")
        self.assertEqual(planned["f"]["why_not"], "证据没指到 Covey 自己的代码")
        later = hs.plan_auto_fix(bugs, {"paused": False, "reasons": []}, fixed_today=1)
        self.assertEqual([row["key"] for row in later if row["auto_fix"]], ["a"])


class RepoTest(StateCase):
    def test_commits_in_the_window(self):
        repo = self.root / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "A",
               "GIT_COMMITTER_EMAIL": "a@example.com"}
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", f"修复投递 {CHAT_ID}"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
        part = hs.repo_part(repo, NOW - HOUR)
        self.assertEqual((part["name"], part["commits"]), ("repo", 1))
        self.assertTrue(part["items"][0]["subject"].startswith("修复投递 oc_…"))
        self.assertEqual(hs.repo_part(self.root / "nowhere", NOW - HOUR)["commits"], 0)


class ScriptTest(StateCase):
    def test_it_writes_the_briefing_where_asked_and_nothing_else(self):
        self.job("1.json", record(1, status="failed", failure_code="protocol_error"))
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        out = self.root / "out" / "today.json"
        out.parent.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = script.main(["--state-dir", str(self.state), "--data-home", str(self.home), "--out", str(out)])
        self.assertEqual(code, 0)
        briefing = json.loads(out.read_text())
        self.assertEqual(briefing["today_bugs"][0]["key"], "job-protocol_error")
        self.assertEqual(oct(out.stat().st_mode & 0o777), "0o600")
        after = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        self.assertEqual(sorted(set(after) - set(before)), ["out", "out/today.json"])
        self.assertIn("daily health scan:", err.getvalue())

    def test_scan_only_prints_the_report(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
            script.main(["--state-dir", str(self.state), "--data-home", str(self.home), "--scan-only"])
        report = json.loads(buffer.getvalue())
        self.assertEqual(report["jobs"]["seen"], 0)
        self.assertNotIn("today_bugs", report)


if __name__ == "__main__":
    unittest.main()
