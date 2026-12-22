"""core/health_scan.py and scripts/daily_health_scan.py: the daily health scan reads only metadata and keeps nothing
private, the circuit breaker opens on a pause or a rollback (and on a marker it cannot read), and the cooldown and the
guard rails decide which bugs are proposed and which are fixed without asking; the briefing keeps the shape the card
reads."""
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
from unittest import mock

from covey.core import daily_briefing as briefings
from covey.core import health_scan as hs
from covey.core import scan_io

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
SHORT_ID = "ou_" + "1111222233334444"
API_KEY = "sk-" + "Zq9" * 12
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "a" * 12 + "." + "b" * 12
PAT = "github_" + "pat_11AAAAAA0123456789_abcdefghijklmnop"


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def zone_iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, hs.ZONE).isoformat(timespec="seconds")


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
    return {"job_id": job_id, "key": f"k{job_id}", "status": status, "updated_at": iso(updated), "topic_id": "a1" * 32,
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

    def index(self, entries, journal_lines=(), noted_after=""):
        """jobs/.index with ``entries`` ({name: updated_at or None}) and a journal whose text after the index's position
        is ``noted_after``."""
        journal = self.state / "jobs" / ".journal"
        head = "".join(f"{line}\n" for line in journal_lines)
        journal.write_text(head + noted_after)
        position = [os.stat(journal).st_ino, len(head.encode())]
        rows = {name: [1, {"status": "done", **({"updated_at": at} if at else {})}] for name, at in entries.items()}
        (self.state / "jobs" / ".index").write_text(json.dumps({"saved_at": NOW, "journal": position,
                                                                "indexed": ["status"], "entries": rows}))

    def scan(self, **kw):
        return hs.scan(hs.Places(state_dir=self.state, data_home=self.home), now=NOW, **kw)


# (what is written, what must be gone from it); ids, keys and tokens built at run time (scripts/privacy_check.py).
LEAKS = (
    (f"给{OPEN_ID}发消息失败", [OPEN_ID]),
    (f"在群{CHAT_ID}推送超时", [CHAT_ID]),
    (f"密钥{API_KEY}无效", [API_KEY]),
    ("访问https://alice:MyPass99@example.com/a?token=secret123报错", ["MyPass99", "secret123"]),
    ("配置password=Hunter2Secret无效", ["Hunter2Secret"]),
    (f"头Bearer {JWT}拒绝", [JWT[:20]]),
    ("长串Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56异常", ["Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56"]),
    ("COVEY_FEISHU_APP_SECRET=top_secret_9911 feishu_app_secret=val_secret_22", ["top_secret_9911", "val_secret_22"]),
    ('{"token": "json_tok_12345", "password": "json_pwd_99", "app_secret": "json_sec_77"}',
     ["json_tok_12345", "json_pwd_99", "json_sec_77"]),
    ("{'access_token': 'py_tok_88888', 'cookie': 'sid=abc98765'}", ["py_tok_88888", "abc98765"]),
    ('log {\\"token\\": \\"esc_tok_4321\\"}', ["esc_tok_4321"]),
    ("Authorization: Basic dXNlcjpzZWNyZXQ=", ["dXNlcjpzZWNyZXQ="]),
    ("Cookie: session=aaa111; theme=bbb222", ["aaa111", "bbb222"]),
    ('cookie="session=aaa111; auth=bbb222"', ["aaa111", "bbb222"]),
    ("lark-cli --token cli_secret_val --app-secret cli_app_sec", ["cli_secret_val", "cli_app_sec"]),
    (f"auth {PAT}", [PAT]),
    ("open '/home/user/my secret dir/plan.md' failed", ["my secret dir", "/home/user"]),
    ("copy to /mnt/disk/alice files/x.txt done", ["alice files"]),
    ("-----BEGIN OPENSSH PRIVATE KEY----- b3BlbnNzaC1rZXktdjE= -----END OPENSSH PRIVATE KEY-----",
     ["BEGIN OPENSSH PRIVATE KEY", "b3BlbnNzaC1rZXktdjE="]),
    ("open file:///home/user/private-project/salary.md failed", ["/home/user", "private-project"]),
    ("redirect https://example.com/cb#access_token=frag_sec_99&state=1", ["frag_sec_99"]),
    ("connect https://alice:p@ssword99@example.com/db", ["ssword99"]),
    ("OSError: not found:/home/user/private-project/data", ["/home/user", "private-project"]),
    ("PATH=/home/user/bin:/home/me/secret-tools", ["/home/me", "secret-tools"]),
    ("read /home/user/my private docs/plan.md failed", ["private docs"]),
    (r"open C:\Users\alice\PrivateDocs\plan.md failed", ["alice", "PrivateDocs"]),
    ("file img_v3_0218b_5dc28718-4f58-454b-a0c8-9ff36 user os_1234567890abcdef tenant ot_abcdef0123456789",
     ["img_v3_0218b", "os_1234567890abcdef", "ot_abcdef0123456789"]),
    (f"ref {MESSAGE_ID}-1-img_v3_0218b_5dc28718", ["img_v3_0218b_5dc28718", MESSAGE_ID]),
    ("doc doxcnAbCdEf0123456789xy and chat ch_web_" + "q1w2e3r4", ["doxcnAbCdEf0123456789xy", "q1w2e3r4"]),
    ("call 13812345678 failed", ["13812345678"]),
    ("peer 2001:0:0:1:2:3:4:5 down", ["2001:0:0:1:2:3:4:5"]),
    ("key Ab12/Cd34+Ef56Gh78Ij90Kl12Mn34Op56Qr78== end", ["Ef56Gh78Ij90Kl12Mn34Op56Qr78"]),
    ("mail leak_alice@example.com to x", ["leak_alice"]),
)
# What cleaning leaves as it is: a repository module, a request's path, a plain link, a clock time, Python's words.
KEPT = ("covey/core/jobs.py:12 and 3/4 done", "op=PUT /open-apis/im/v1/messages", "see http://example.org/doc",
        "at 12:34:56 KeyError: 'author'", "ValueError: list.remove(x): x not in list", "on_message_received")


class RedactTest(unittest.TestCase):
    def test_paths_keep_a_module_or_a_file_name_and_drop_folders(self):
        self.assertEqual(hs.redact("open /home/user/work/private-project failed"), "open <路径> failed")
        self.assertEqual(hs.redact("at /home/user/notes/plan.md"), "at …/plan.md")
        self.assertEqual(hs.redact('File "/usr/lib/python3/site-packages/lark_oapi/ws/client.py"'),
                         'File "lark_oapi/ws/client.py"')
        self.assertEqual(hs.redact("/opt/x/releases/abc12345/covey/core/jobs.py:12"), "covey/core/jobs.py:12")
        self.assertEqual(hs.redact("read ~/.ssh/config"), "read <路径>")
        self.assertEqual(hs.redact("open /var/log/a failed because timeout happened in covey/core/jobs.py"),
                         "open <路径> failed because timeout happened in covey/core/jobs.py")
        self.assertEqual(hs.redact("cd /home/user/a then open covey/core/x.py"), "cd <路径> then open covey/core/x.py")
        self.assertEqual(hs.redact("save /Users/me/Library/Application Support/Code/x.json"), "save …/x.json")
        self.assertEqual(hs.redact('open "/srv/my app/data dir/a b.md" failed'), 'open "…/a b.md" failed')
        self.assertEqual(hs.redact('call "/open-apis/im/v1/messages" 400'), 'call "/open-apis/im/v1/messages" 400')

    def test_nothing_private_is_left_in_any_shape_it_comes_in(self):
        for raw, gone in LEAKS:
            with self.subTest(raw[:40]):
                out = hs.redact(raw)
                for piece in gone:
                    self.assertNotIn(piece, out)

    def test_what_is_not_private_stays(self):
        for raw in KEPT:
            with self.subTest(raw):
                self.assertEqual(hs.redact(raw), raw)
        self.assertEqual(hs.redact(f"user {OPEN_ID} mail a@example.com"), "user ou_… mail <邮箱>")
        self.assertEqual(hs.redact("https://bob:pw@example.com/path/x?token=abc123&id=9"), "https://example.com/path/x?…")

    def test_a_query_after_a_link_cut_before_its_scheme_goes_too(self):
        self.assertEqual(hs.redact('n/client/helpdesk/open?id=6626260912531570952", "x"'), 'n/client/helpdesk/open?…", "x"')

    def test_a_long_line_is_cut_where_it_says_so_and_no_line_takes_long(self):
        out = hs.redact("Error: " + "abc123 " * 140_000)
        self.assertLess(len(out), scan_io.LINE_CHARS + 40)
        self.assertIn("后面还有", out)
        for line in ("Error: " + "/a" * 100_000, "Error: " + "a:" * 100_000, "Error: " + "a1b2c3d4" * 25_000,
                     "Error: " + "'abc' " * 30_000, "Error: " + "::" * 25_000, "x" * 4000 + "@" + "a." * 2000,
                     "Error: https://example.com/" + "a/b/c/" * 15_000 + "?k=v", "Error: " + "token=" * 30_000,
                     "Error: " + "word " * 819 + "/a b" * 1000, "Error: /home" + "/a b c d" * 2000,
                     "Error: '/a/" + "b " * 30_000, "Error: " + "'/a/b" * 30_000 + "'"):
            started = time.monotonic()
            hs.signature(line)
            hs.clean(line)
            self.assertLess(time.monotonic() - started, 0.5, line[:30])

    def test_one_error_with_other_numbers_ids_and_quoted_words_is_one_signature(self):
        one = hs.signature("web sync push failed (1): WebError: http 502 key=answer-0b5755cab5 at 0x7f3a2c1e5d90 'a'")
        two = hs.signature("web sync push failed (3): WebError: http 500 key=answer-99aa77bb66 at 0x7f00aa11bb22 'bcd'")
        self.assertEqual(one, two)

    def test_a_field_is_kept_only_in_its_shape(self):
        self.assertEqual(hs.kept("claude-opus-5-5[1m]", hs.NAME), "claude-opus-5-5[1m]")
        self.assertEqual(hs.kept("m_/home/user/priv", hs.NAME), "?")
        self.assertEqual(hs.kept(SHORT_ID, hs.WORD, "other"), "other")
        self.assertEqual(hs.kept("err_alice@example.com", hs.WORD, "other"), "other")
        self.assertEqual(hs.kept(None, hs.WORD), "")

    def test_a_model_s_name_is_kept_as_it_is_and_nothing_private_in_it(self):
        for name in ("flux/gemini-4-neon-261118", "gemini-4-neon-261118-preview", "anthropic/claude-opus-4-5-20251101",
                     "claude-opus-5-5[1m]", "agy", "us.anthropic.claude-opus-5-5:0"):
            self.assertEqual(hs.model_name(name), name)
        for name in ("m_/home/user/priv", "/abs/x", "~/x", "a/b/c/d", f"x/{API_KEY}", SHORT_ID, "a@example.com",
                     "192.0.2.1", "a b", "model=x", "x" * 61):
            self.assertEqual(hs.model_name(name), "?", name)
        self.assertEqual((hs.model_name(""), hs.model_name(None), hs.model_name(3)), ("", "", ""))

    def test_clean_cuts_with_an_ellipsis(self):
        self.assertEqual(hs.clean("x" * 500, 10), "x" * 9 + "…")


class JobsTest(StateCase):
    def test_job_of_never_reads_what_the_owner_or_the_model_wrote(self):
        raw = Recorder(record(1, fact_check={"files": {"unfound": ["a.py"]}, "commits": {"unknown": []},
                                             "tests": {"claimed": True, "ran": False}}))
        job = hs.job_of(raw)
        self.assertEqual(job.fact, (1, 0, True, 1, 0))  # Then: relative paths not found (实查退回's), commits not checked.
        self.assertFalse(raw.read & {*hs.BODY_FIELDS, "workdir", "chat_id", "sender_id", "card_message_id"})

    def test_a_delivered_commit_not_checked_is_counted_and_set_right_once_it_is(self):
        def fact(*unchecked):
            return {"files": {"unfound": []}, "commits": {"unknown": []}, "tests": {"claimed": False, "ran": False},
                    "checks": {"unchecked": list(unchecked)}}
        jobs = [hs.job_of(record(n, fact_check=fact(*left), fact_bounce={"reasons": ["checks"], "how": "replaced"}))
                for n, left in ((1, ["0bad0bad1"]), (2, []))]
        found = hs.checks_part(jobs)["fact_check"]
        self.assertEqual((found["commits_unchecked"], found["doubtful"], found["jobs"]), (1, 1, [1]))
        self.assertEqual((found["sent_back"], found["sent_back_fixed"]), (2, 1))

    def test_a_field_of_another_shape_is_left_out(self):
        job = hs.job_of({**record(1, status="failed", topic_id="oc_1111222233334444_private",
                                  failure_code="err_alice@example.com", model="m_/home/user/priv",
                                  elapsed_seconds="nan"), "job_id": "inf"})
        self.assertEqual((job.topic_id, job.code, job.model, job.job_id, job.elapsed), ("", "other", "?", 0, 0.0))
        job = hs.job_of(record(1, harness_id="agy", model="flux/gemini-4-neon-261118"))
        self.assertEqual((job.harness, job.model), ("agy", "flux/gemini-4-neon-261118"))
        hs.jobs_part([job, hs.job_of(record(2, elapsed_seconds=float("inf")))])

    def read_jobs(self) -> tuple:
        folder = self.state / "jobs"
        return hs.read_jobs(folder, NOW - 24 * HOUR, hs.Reads(10), hs.read_json(folder / ".index"))

    def test_the_index_and_the_journal_find_the_records_changed_in_the_window(self):
        self.job("old.json", record(1, updated=NOW - 30 * HOUR))
        self.job("new.json", record(2, status="failed", failure_code="storage_failed"))
        self.job("late.json", record(3))  # Written after the index was saved: only the journal names it.
        self.job("half.json", record(4))  # Its note is still being written: not whole, not read.
        self.index({"old.json": iso(NOW - 30 * HOUR), "new.json": iso(NOW - HOUR)}, ["old.json"],
                   "late.json\n.index.tmp\nhalf.js")
        jobs, how, notes = self.read_jobs()
        self.assertEqual((sorted(job.job_id for job in jobs), how, notes), ([2, 3], "index", []))

    def test_an_index_entry_with_no_time_is_read_to_see(self):
        self.job("a.json", record(1, updated=NOW - 60))
        self.job("b.json", record(2, status="failed", failure_code="storage_failed", updated=NOW - 30))
        self.index({"a.json": iso(NOW - 60), "b.json": None})
        jobs, how, _ = self.read_jobs()
        self.assertEqual((sorted(job.job_id for job in jobs), how), ([1, 2], "index"))

    def test_without_a_usable_index_each_file_s_mtime_says(self):
        self.job("old.json", record(1, updated=NOW - 30 * HOUR), mtime=NOW - 30 * HOUR)
        self.job("new.json", record(2))
        for broken in ("none", "relist", "replaced journal", "no times"):
            with self.subTest(broken):
                if broken == "relist":
                    self.index({"old.json": iso(NOW - 30 * HOUR)}, (), "!\nnew.json\n")
                if broken == "replaced journal":
                    self.index({"old.json": iso(NOW - 30 * HOUR)})
                    index = json.loads((self.state / "jobs" / ".index").read_text())
                    index["journal"][0] += 1
                    (self.state / "jobs" / ".index").write_text(json.dumps(index))
                if broken == "no times":
                    self.index({"old.json": None})
                jobs, how, _ = self.read_jobs()
                self.assertEqual(([job.job_id for job in jobs], how), ([2], "mtime"))

    def test_a_missing_folder_or_a_record_that_breaks_the_read_is_said(self):
        shutil.rmtree(self.state / "jobs")
        self.assertIn("没有 jobs 目录", self.scan()["notes"])
        (self.state / "jobs").mkdir()
        self.job("1.json", record(1))
        self.job("2.json", record(2))
        (self.state / "jobs" / "3.json").write_text("{not json")
        real = hs.job_of
        with mock.patch.object(hs, "job_of", side_effect=lambda raw: real(raw) if raw["job_id"] == 1 else 1 / 0):
            report = self.scan()
        self.assertEqual((report["jobs"]["seen"], report["jobs"]["failed"]), (1, 1))
        self.assertIn("1 份任务记录读的时候出错（ZeroDivisionError），没算进来", report["notes"])
        self.assertIn("1 份任务记录读不出", report["notes"])

    def test_what_went_wrong_by_kind_as_covey_tells_it(self):
        rows = [record(1, status="failed", failure_code="server_fault"), record(2, status="failed", failure_code="timeout"),
                record(3, status="interrupted", interrupted_by="restart"), record(4, status="cancelled"),
                record(5, status="failed", failure_code="storage_failed"), record(6, status="interrupted"),
                record(7, latency_ms={"first_output_ms": 400_000, "delivery_ms": 90_000}),
                record(8, status="timed_out", failure_code="timeout"), record(9, status="failed", failure_code="max_turns"),
                record(10, status="cancelled", cancel_requested_by="owner", failure_code="cancelled"),
                record(11, status="failed", policy_stop={"category": "cyber"}),
                record(12, status="failed", runner_start_failed=True),
                record(13, status="failed", execution_status="done"),
                record(14, status="failed", failure_code="workdir_missing"),
                record(15, status="cancelled", cancel_requested_by="member")]
        for row in rows:
            self.job(f"{row['job_id']}.json", row)
        report = self.scan()
        jobs = report["jobs"]
        self.assertEqual(jobs["wrong"], {"failed": 6, "timeout": 2, "limit": 1, "interrupted": 1, "restart": 1})
        self.assertEqual(jobs["external"], 4)
        self.assertEqual(jobs["slow"]["by_stage"], {"first_output_ms": 1, "delivery_ms": 1})
        bugs = {bug["key"]: bug for bug in hs.bug_candidates(report)}
        for external in ("server_fault", "max_turns", "policy", "workdir_missing", "member_stopped", "cancelled"):
            self.assertNotIn(f"job-{external}", bugs)
        self.assertTrue(bugs["job-storage_failed"]["hard"])
        self.assertTrue(bugs["job-undelivered"]["hard"])
        self.assertFalse(bugs["job-timeout"]["hard"])
        self.assertFalse(bugs["job-start_failed"]["hard"])
        self.assertEqual(bugs["job-timeout"]["title"], "2 轮停住了（到了任务的时间上限）")
        self.assertEqual(bugs["slow-first_output_ms"]["evidence"], "#7")
        planned = {bug["key"]: bug for bug in hs.plan_auto_fix(list(bugs.values()), {"paused": False, "reasons": []})}
        self.assertEqual(planned["job-undelivered"]["why_not"], "涉及对外发消息，交给你定")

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
        self.assertEqual((log["files"], log["unread"]), (["bridge.log"], []))
        rows = {row["signature"].split(" ")[0]: row for row in log["errors"]}
        self.assertEqual(rows["web"]["count"], 2)
        for quiet in ("feishu", "app", "Task", "future:"):
            self.assertNotIn(quiet, rows)
        crash = rows["KeyError:"]
        self.assertEqual(crash["stack"], ["covey/app/turns/worker.py:120 run", "covey/core/jobs.py:88 settle"])
        self.assertTrue(crash["own_code"])
        self.assertNotIn("/home/", crash["sample"])
        self.assertTrue(crash["first"].endswith("+08:00"))
        self.assertTrue(rows["rejected"]["own_code"])
        self.assertTrue(rows["websockets.exceptions.ConnectionClosedOK:"]["library"])
        self.assertTrue(rows["[Lark]"]["library"])
        self.assertEqual(log["slow_io"], {"count": 1, "by_op": {"读文件": {"count": 1, "max_s": 2.5}}})
        bugs = {bug["key"]: bug for bug in hs.bug_candidates(self.scan())}
        self.assertEqual(bugs["log-library"]["count"], 2)
        self.assertEqual(sum(1 for bug in bugs.values() if bug["hard"]), 2)

    def test_a_frame_keeps_its_module_or_its_name_and_a_function_only_when_it_is_one(self):
        self.write_log([
            f"{stamp(NOW - 60)} crash",
            "Traceback (most recent call last):",
            f'  File "/api/v1/{SHORT_ID}/secret.py", line 10, in leak_alice@example.com',
            "    boom()",
            f'  File "private_dir/{SHORT_ID}/a.py", line 20, in f_{API_KEY}',
            "    raise RuntimeError('x')",
            "RuntimeError: x",
            f"{stamp(NOW - 50)} slow /home/user/private-project/db.sqlite read: 3.2 s so far",
            f"{stamp(NOW - 40)} slow 读文件 x.json: ... s so far",
            f"{stamp(NOW - 30)} slow 写文件 x.json: 1.2.3 s so far",
        ])
        log = self.scan()["log"]
        self.assertEqual(log["errors"][0]["stack"], ["…/secret.py:10 ?", "…/a.py:20 ?"])
        self.assertEqual(log["slow_io"]["by_op"], {"其他": {"count": 1, "max_s": 3.2}})
        dumped = json.dumps(log, ensure_ascii=False)
        for gone in (SHORT_ID, "alice", API_KEY, "private-project", "private_dir"):
            self.assertNotIn(gone, dumped)

    def test_a_file_that_cannot_be_read_does_not_lose_the_others(self):
        self.write_log([f"{stamp(NOW - 60)} KeyError in covey/core/jobs.py"], name="bridge.log.1")
        (self.state / "bridge.log").mkdir()  # Listed and dated like a log, refused when opened.
        report = self.scan()
        self.assertEqual(report["log"]["count"], 1)
        self.assertEqual(report["log"]["unread"], ["bridge.log（IsADirectoryError）"])
        self.assertIn("bridge.log 没读全：bridge.log（IsADirectoryError）", report["notes"])

    def test_a_log_that_cannot_be_looked_at_is_said_and_the_others_read(self):
        self.write_log([f"{stamp(NOW - 60)} KeyError in covey/core/jobs.py"])
        os.symlink("bridge.log.2", self.state / "bridge.log.2")  # Its stat loops.
        report = self.scan()
        self.assertEqual(report["log"]["count"], 1)
        self.assertEqual(report["log"]["unread"], ["bridge.log.2（OSError）"])


class AutoReleaseTest(StateCase):
    def setUp(self):
        super().setUp()
        (self.home / "auto-release").mkdir()

    def rollback_run(self, started: float, at: float, text="$ install upgrade --allow-rollback /home/user/x\nexit=0\n"):
        name = dt.datetime.fromtimestamp(started).strftime("%Y%m%d-%H%M%S") + "-4242-autorelease"
        folder = self.home / "deploy-runs" / name
        folder.mkdir(parents=True)
        (folder / "rollback.log").write_text(text)
        os.utime(folder / "rollback.log", (at, at))

    def put(self, name, text):
        (self.home / "auto-release" / name).write_text(text if isinstance(text, str) else json.dumps(text))

    def test_nothing_paused_nothing_rolled_back_keeps_it_closed(self):
        self.rollback_run(NOW - 40 * HOUR, NOW - 40 * HOUR)
        self.put("rollback.json", {"at": NOW - 30 * HOUR, "from": "r2", "to": "r1"})
        self.assertEqual(hs.circuit_breaker(self.scan()), {"paused": False, "reasons": []})

    def test_a_pause_opens_the_breaker_with_its_reason(self):
        self.put("paused.json", {"at": "2026-12-15T10:00:00+0800",
                                 "reason": f"部署后没通过，日志在 /home/user/runs/x，找 {OPEN_ID}"})
        report = self.scan()
        breaker = hs.circuit_breaker(report)
        self.assertTrue(breaker["paused"])
        self.assertIn("部署后没通过", breaker["reasons"][0])
        self.assertNotIn(OPEN_ID, breaker["reasons"][0])
        self.assertNotIn("/home/", breaker["reasons"][0])
        self.assertEqual(report["auto_release"]["paused_at"], "2026-12-15T10:00:00+08:00")

    def test_a_pause_marker_that_cannot_be_read_is_a_pause(self):
        for text in ('{"reason": "paused', "", '["paused"]', json.dumps({"at": f"x {SHORT_ID}", "reason": ""})):
            with self.subTest(text):
                self.put("paused.json", text)
                report = self.scan()
                self.assertTrue(hs.circuit_breaker(report)["paused"])
                self.assertNotIn(SHORT_ID, json.dumps(report["auto_release"]))

    def test_a_rollback_in_the_window_opens_it_however_long_ago_its_run_began(self):
        cases = (("exit=1\n", False), ("exit=4\n", True), ("$ x\n" + "padding " * 900 + "\nexit=0\n", True), ("$ x\n", None),
                 ("$ install upgrade --allow-rollback\nexit=1\n--- stdout\n" + "exit=0\n" + "step ok\n" * 900, False),
                 ("$ install upgrade --allow-rollback\nexit=0\n--- stderr\n" + "warning\n" * 900, True))
        for text, ok in cases:
            with self.subTest(ok=ok, size=len(text)):
                shutil.rmtree(self.home / "deploy-runs", ignore_errors=True)
                self.rollback_run(NOW - 32 * HOUR, NOW - 2 * HOUR, text)
                report = self.scan()
                self.assertEqual([row["ok"] for row in report["auto_release"]["rollbacks"]], [ok])
                breaker = hs.circuit_breaker(report)
                self.assertTrue(breaker["paused"])
                self.assertEqual("回滚也没成功" in breaker["reasons"][0], ok is False)

    def test_the_window_s_edge(self):
        since = float(int(NOW) - 24 * HOUR)  # Whole seconds: a network disk may keep no part of a second.
        for at, seen in ((since, True), (since - 1, False)):
            with self.subTest(at=at):
                shutil.rmtree(self.home / "deploy-runs", ignore_errors=True)
                self.rollback_run(NOW - 2 * HOUR, at)
                self.assertEqual(bool(hs.auto_release_part(self.home, since)["rollbacks"]), seen)

    def test_folders_that_cannot_be_looked_at_are_said_not_raised(self):
        (self.home / "deploy-runs").write_text("")  # Listing it raises NotADirectoryError.
        report = self.scan()
        self.assertEqual(report["auto_release"]["problem"], "deploy-runs 列不出（NotADirectoryError），回滚可能看漏")
        self.assertIn(report["auto_release"]["problem"], report["notes"])
        with mock.patch.object(hs.Path, "is_dir", side_effect=PermissionError):
            part = hs.auto_release_part(self.home, NOW - 24 * HOUR)
        self.assertEqual((part["present"], part["problem"]),
                         (False, "auto-release 目录看不了（PermissionError），回滚可能看漏"))

    def test_the_rollback_marker_counts_once_and_when_unreadable(self):
        self.put("rollback.json", {"at": NOW - 3 * HOUR, "run": "/home/user/deploy-runs/x", "from": "/home/user/r2",
                                   "to": "20261215-1"})
        rows = self.scan()["auto_release"]["rollbacks"]
        self.assertEqual([(row["source"], row["from"], row["to"]) for row in rows], [("rollback.json", "?", "20261215-1")])
        self.rollback_run(NOW - 3 * HOUR, NOW - 2.5 * HOUR)  # The same rollback, ended: one row.
        self.assertEqual([row["source"] for row in self.scan()["auto_release"]["rollbacks"]], ["rollback.log"])
        shutil.rmtree(self.home / "deploy-runs")
        for text in ('{"at": ', json.dumps({"from": "a"}), '{"at": NaN}', '{"at": Infinity}', json.dumps({"at": "soon"})):
            with self.subTest(text):
                self.put("rollback.json", text)
                breaker = hs.circuit_breaker(self.scan())
                self.assertEqual(breaker, {"paused": True, "reasons": ["rollback.json 读不出或没写时间，按回滚过算"]})

    def test_the_round_under_way_rolling_back_opens_it(self):
        for step, paused in (({"started_at": NOW - 60}, True), ({"ended_at": iso(NOW - 60)}, True), ({}, True),
                             ({"started_at": NOW - 30 * HOUR, "ended_at": NOW - 30 * HOUR}, False)):
            with self.subTest(step):
                self.put("current.json", {"state": "/home/user/x", "step": "rollback",
                                          "steps": [{"key": "rollback", "state": "failed", **step}]})
                report = self.scan()
                self.assertEqual(hs.circuit_breaker(report)["paused"], paused)
                self.assertEqual(report["auto_release"]["last_round"]["state"], "other")

    def test_an_open_breaker_fixes_nothing(self):
        bugs = [{"key": "a", "title": "x", "hard": True, "evidence": "", "stack": [], "count": 1}]
        planned = hs.plan_auto_fix(bugs, {"paused": True, "reasons": ["r"]})
        self.assertEqual((planned[0]["auto_fix"], planned[0]["why_not"], planned[0]["status"]),
                         (False, "上线熔断中，自动修暂停", ""))


class MemoryGuardTest(StateCase):
    def events(self, name, events, extra=""):
        folder = self.home / "bridge-services" / "memory-guard"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("".join(json.dumps(event) + "\n" for event in events) + extra)

    def test_only_kills_that_took_count_and_no_command_line_is_kept(self):
        kill = {"time": iso(NOW - HOUR), "kind": "kill", "rule": "search_rss", "comm": "rg", "rss_mib": "8800",
                "cmd": f"rg {API_KEY} /home/user/secret", "capture": "/home/user/captures/x.json"}
        self.events("events.1.jsonl", [{**kill, "result": "killed"}, {**kill, "result": "not_enabled"}])
        self.events("events.jsonl", [
            {"time": iso(NOW - 30 * HOUR), "kind": "kill", "rule": "search_rss", "result": "killed"},
            {**kill, "result": "kill_pending"}, {**kill, "result": "exited_before_kill"},
            {**kill, "result": "permission_denied", "rss_mib": "nan"},
            {"time": iso(NOW - HOUR), "kind": "kill", "rule": "group_rss", "result": "killed", "killed": 3},
            {"time": iso(NOW - HOUR), "kind": "alert", "rule": SHORT_ID, "comm": "/home/user/priv", "rss_mib": 65657}],
            extra="not json\n")
        report = self.scan()
        guard = report["memory_guard"]
        self.assertEqual((guard["events"], guard["kills"], guard["bad_lines"]), (7, 5, 1))
        self.assertEqual(max(row["max_rss_mib"] for row in guard["by_rule"]), 65657)
        dumped = json.dumps(guard)
        for gone in (API_KEY, "/home/", SHORT_ID):
            self.assertNotIn(gone, dumped)
        self.assertIn("内存看门狗记录有 1 行读不出", report["notes"])
        bugs = {bug["key"]: bug for bug in hs.bug_candidates(report)}
        self.assertEqual(bugs["memory-guard-kill"]["title"], "内存看门狗杀了 5 次进程（group_rss、search_rss）")

    def test_a_kill_that_did_not_take_is_no_bug(self):
        self.events("events.jsonl", [{"time": iso(NOW - HOUR), "kind": "kill", "rule": "search_rss",
                                      "result": "not_enabled"}])
        report = self.scan()
        self.assertEqual(report["memory_guard"]["kills"], 0)
        self.assertNotIn("memory-guard-kill", {bug["key"] for bug in hs.bug_candidates(report)})


class CooldownTest(StateCase):
    def write_cooldown(self, items, version=1, days=hs.COOLDOWN_DAYS):
        folder = self.state / hs.BRIEFINGS
        folder.mkdir(exist_ok=True)
        (folder / hs.COOLDOWN).write_text(json.dumps({"version": version, "items": items}, ensure_ascii=False))
        return hs.load_cooldown(folder / hs.COOLDOWN, days)

    def test_fingerprints_ignore_counts_case_and_punctuation(self):
        self.assertEqual(hs.fingerprint("3 轮停住了（storage_failed）"), hs.fingerprint("12 轮停住了 storage_failed"))
        self.assertNotEqual(hs.fingerprint("停住了（storage_failed）"), hs.fingerprint("停住了（timeout）"))
        self.assertEqual(hs.stable_key("feature", "网页加日报入口"), hs.stable_key("feature", "网页加日报入口！"))

    def test_a_title_with_no_letter_has_no_fingerprint_and_matches_by_key_only(self):
        for title in ("12345", "---", "", "!!! 404", None):
            self.assertEqual(hs.fingerprint(title), "")
        self.assertNotEqual(hs.stable_key("bug", "404"), hs.stable_key("bug", "500"))
        self.assertRegex(hs.stable_key("bug", "404"), hs.KEY)
        ledger = self.write_cooldown({"k1": {"title": "404", "status": "skipped", "updated_at": zone_iso(NOW - HOUR)}})
        self.assertIsNone(hs.cooling(ledger.items, "k2", "500", NOW))
        self.assertEqual(hs.cooling(ledger.items, "k1", "500", NOW).key, "k1")

    def test_load_keeps_items_of_the_contract_and_counts_the_rest(self):
        ledger = self.write_cooldown({
            "a": {"title": "A", "status": "skipped", "updated_at": zone_iso(NOW - HOUR),
                  "expires_at": zone_iso(NOW + HOUR), "briefing_id": "2026-12-15"},
            "b": {"title": "B", "status": "approved", "updated_at": zone_iso(NOW - HOUR)},
            "c": {"title": "C", "status": "picked", "updated_at": zone_iso(NOW)},
            "d": {"title": "D", "status": "skipped", "updated_at": NOW - HOUR},
            "e": {"title": "E", "status": "skipped", "updated_at": zone_iso(NOW), "expires_at": "soon"},
            "-bad key": {"title": "F", "status": "skipped", "updated_at": zone_iso(NOW)},
            "g": "not an item"}, days=3)
        self.assertTrue(ledger.loaded)
        self.assertEqual([item.key for item in ledger.items], ["a", "b"])
        self.assertEqual(ledger.items[1].expires_at, int(NOW - HOUR) + 3 * 86400)
        self.assertEqual(ledger.notes, ("cooldown.json 有 5 条格式不对，没算进冷却",))

    def test_a_ledger_that_is_there_and_cannot_be_read_is_not_taken_as_empty(self):
        self.assertEqual(self.write_cooldown({}, version=2), hs.Ledger(loaded=False, notes=("cooldown.json 不是第 1 版的格式",)))
        (self.state / hs.BRIEFINGS / hs.COOLDOWN).write_text("{")
        self.assertFalse(hs.load_cooldown(self.state / hs.BRIEFINGS / hs.COOLDOWN).loaded)
        self.assertEqual(hs.load_cooldown(self.root / "missing.json"), hs.Ledger())
        self.job("1.json", record(1, status="failed", failure_code="storage_failed"))
        out = hs.briefing(self.scan(), hs.Ledger(loaded=False, notes=("x",)), now=NOW)
        self.assertEqual(out["cooldown"], {"loaded": False, "items": 0, "notes": ["x"]})
        self.assertEqual([bug["why_not"] for bug in out["today_bugs"]], ["冷却记录读不出，今天不自动修"])

    def test_a_cooling_proposal_is_matched_by_key_or_title_until_it_expires(self):
        ledger = self.write_cooldown({
            "job-storage_failed": {"title": "x", "status": "skipped", "updated_at": zone_iso(NOW - HOUR)},
            "old": {"title": "2 轮停住了（timeout）", "status": "skipped", "updated_at": zone_iso(NOW - 20 * 86400)},
            "renamed": {"title": "内存看门狗杀了 3 次进程（search_rss）", "status": "approved",
                        "updated_at": zone_iso(NOW - HOUR)}})
        self.assertEqual(hs.cooling(ledger.items, "job-storage_failed", "停住了", NOW).status, "skipped")
        self.assertIsNone(hs.cooling(ledger.items, "job-timeout", "5 轮停住了（timeout）", NOW))
        self.assertEqual(hs.cooling(ledger.items, "memory-guard-kill", "内存看门狗杀了 9 次进程（search_rss）", NOW).key,
                         "renamed")

    def test_the_briefing_leaves_out_cooling_bugs_and_says_what_became_of_the_last_proposals(self):
        self.job("1.json", record(1, status="failed", failure_code="storage_failed"))
        self.job("2.json", record(2, status="failed", failure_code="protocol_error"))
        ledger = self.write_cooldown({
            "job-storage_failed": {"title": "x", "status": "skipped", "updated_at": zone_iso(NOW - HOUR)},
            "feature-a": {"title": "A", "status": "approved", "updated_at": zone_iso(NOW - HOUR)}})
        previous = {"today_features": [{"key": "feature-a", "title": "A"},
                                       {"key": "feature-b", "title": f"修 /home/user/secret 给 {SHORT_ID}"},
                                       {"key": "../x", "title": "bad key"}],
                    "today_bugs": [{"key": "job-storage_failed", "title": "x"}]}
        out = hs.briefing(self.scan(), ledger, previous, NOW)
        self.assertEqual([bug["key"] for bug in out["today_bugs"]], ["job-protocol_error"])
        self.assertEqual(out["cooled"][0]["key"], "job-storage_failed")
        self.assertEqual(out["previous_outcomes"], [
            {"kind": "feature", "key": "feature-a", "title": "A", "status": "approved"},
            {"kind": "feature", "key": "feature-b", "title": "修 <路径> 给 ou_…", "status": "pending"},
            {"kind": "bug", "key": "job-storage_failed", "title": "x", "status": "skipped"}])


class GuardRailTest(unittest.TestCase):
    def test_no_go_areas_and_what_is_not_one(self):
        cases = (("改了 covey/app/access.py 的 admit", "权限"), ("ValueError in covey/core/danger_guard.py", "权限"),
                 ("maintenance 删除旧记录", "删除"), ("OSError in covey/core/maintenance.py prune", "删除"),
                 ("3 轮停住了（cleanup_unconfirmed）", "删除"), ("KeyError in covey/feishu/messenger.py", "对外发消息"),
                 ("RuntimeError in covey/app/proxy/proxy_send.py", "对外发消息"), ("delivery not delivered", "对外发消息"),
                 ("网页三栏布局错位", "页面布局"), ("RenderError in client/src/pages/Workbench.tsx", "页面布局"),
                 ("covey/cards/answer_card.py:30 build", "页面布局"),
                 ("KeyError in covey/core/jobs.py settle", ""), ("covey/app/web/web_sync.py:120 push", ""),
                 ("ValueError: list.remove(x): x not in list", ""), ("KeyError: 'author' covey/core/delivery_pipeline.py", ""),
                 ("BrokenPipeError on ipc send covey/core/live_channel.py:80 send", ""),
                 ("PermissionError reading local cache covey/core/file_cache.py:30 load", ""))
        for text, area in cases:
            with self.subTest(text):
                self.assertEqual(hs.no_go(text), area)

    def test_the_whole_signature_is_read_not_the_shortened_title(self):
        sig = "something failed during routine sync while calling covey/app/access.py admit"
        bug = {"key": "log-x", "title": hs.clip(f"bridge.log 报错：{sig}", hs.TITLE_CHARS), "hard": True,
               "signature": sig, "stack": [], "count": 1}
        self.assertNotIn("access", bug["title"])
        self.assertEqual(hs.plan_auto_fix([bug], {"paused": False, "reasons": []})[0]["why_not"], "涉及权限，交给你定")

    def test_at_most_the_day_s_count_of_hard_bugs_outside_the_no_go_areas_first(self):
        def bug(key, hard=True, title="KeyError in settle", stack=()):
            return {"key": key, "title": title, "hard": hard, "signature": title, "evidence": "send 了一条",
                    "stack": list(stack), "count": 1}
        bugs = [bug("f", hard=False), bug("a"), bug("b", title="delivery not delivered"),
                bug("c", stack=["covey/app/access.py:3 admit"]), bug("d"), bug("e")]
        planned = hs.plan_auto_fix(bugs, {"paused": False, "reasons": []})
        self.assertEqual([(row["key"], row["status"]) for row in planned[:2]], [("a", "待自动修"), ("d", "待自动修")])
        why = {row["key"]: row["why_not"] for row in planned}
        self.assertEqual(why["b"], "涉及对外发消息，交给你定")
        self.assertEqual(why["c"], "涉及权限，交给你定")
        self.assertEqual(why["e"], "今天自动修已满 2 个")
        self.assertEqual(why["f"], "证据没指到 Covey 自己的代码")
        later = hs.plan_auto_fix(bugs, {"paused": False, "reasons": []}, fixed_today=1)
        self.assertEqual([row["key"] for row in later if row["auto_fix"]], ["a"])


class BriefingTest(StateCase):
    def commit_repo(self, *subjects):
        repo = self.root / "covey"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "A",
               "GIT_COMMITTER_EMAIL": "a@example.com"}
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, env=env, capture_output=True)
        for subject in subjects:
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "--allow-empty-message", "-m", subject],
                           check=True, env=env, capture_output=True)
        return repo

    def test_the_shape_the_card_reads(self):
        repo = self.commit_repo(f"修复投递 {CHAT_ID}", "网页加日报入口", "Test map rebuilt for the batch of x",
                                "Pin core 0123abcd（合入后自动上线）")
        self.job("1.json", record(1, status="failed", failure_code="protocol_error"))
        (self.state / "bridge.log").write_text(f"{stamp(NOW - 60)} KeyError in covey/core/jobs.py settle\n")
        report = hs.scan(hs.Places(state_dir=self.state, data_home=self.home, repos=(repo,)), now=NOW)
        out = hs.briefing(report, now=NOW)
        self.assertEqual(out["date"], dt.datetime.fromtimestamp(NOW, hs.ZONE).strftime("%Y-%m-%d"))
        self.assertTrue(out["health"]["generated_at"].endswith("+08:00"))
        self.assertEqual(out["circuit_breaker"], {"paused": False, "reasons": []})
        self.assertEqual(sorted((row["kind"], row["title"]) for row in out["yesterday"]),
                         [("bug", "修复投递 oc_…"), ("feature", "网页加日报入口")])
        self.assertTrue(all(row["ref"].startswith("covey@") and len(row["ref"]) <= 40 for row in out["yesterday"]))
        self.assertTrue(out["today_bugs"])
        for bug in out["today_bugs"]:
            self.assertRegex(bug["key"], hs.KEY)
            self.assertLessEqual(len(bug["title"]), 80)
            self.assertLessEqual(len(bug["why_not"]), 160)
            self.assertEqual(bug["status"], "待自动修" if bug["auto_fix"] else "")
            self.assertLessEqual({"key", "title", "hard", "auto_fix", "why_not", "status"}, set(bug))
        self.assertEqual((out["today_features"], out["fleet_note"], out["previous_outcomes"]), ([], "", []))

    def test_a_commit_with_no_subject_still_has_a_title(self):
        repo = self.commit_repo("   ")
        report = hs.scan(hs.Places(state_dir=self.state, data_home=self.home, repos=(repo,)), now=NOW)
        [row] = hs.briefing(report, now=NOW)["yesterday"]
        self.assertRegex(row["title"], r"\A提交 [0-9a-f]{7,} 没写说明\Z")
        report["repos"][0]["items"][0]["subject"] = "   "  # However the report says it.
        self.assertEqual(hs.briefing(report, now=NOW)["yesterday"], [row])

    def test_the_date_is_china_s(self):
        at = dt.datetime(2026, 12, 15, 16, 30, tzinfo=dt.timezone.utc).timestamp()  # 2026-12-16 00:30 China time.
        out = hs.briefing(hs.scan(hs.Places(state_dir=self.state), now=at), now=at)
        self.assertEqual((out["date"], out["health"]["generated_at"]), ("2026-12-16", "2026-12-16T00:30:00+08:00"))
        folder = self.state / hs.BRIEFINGS
        folder.mkdir()
        (folder / "2026-12-15.json").write_text(json.dumps({"date": "2026-12-15"}))
        self.assertEqual(hs.previous_briefing(self.state, at), {"date": "2026-12-15"})

    def test_config_sets_the_day_s_count_and_wrong_values_say_so(self):
        (self.state / "bridge.log").write_text("".join(f"{stamp(NOW - 60)} KeyError {key}x in covey/core/jobs.py\n"
                                                       for key in ("a", "b", "c")))
        folder = self.state / hs.BRIEFINGS
        folder.mkdir()
        (folder / hs.CONFIG).write_text(json.dumps({"max_bugs_per_day": 1, "cooldown_days": 30}))
        settings, notes = hs.load_settings(self.state)
        self.assertEqual((settings, notes), ({"max_bugs_per_day": 1, "cooldown_days": 30}, []))
        out = hs.briefing(self.scan(), now=NOW, settings=settings)
        self.assertEqual(sum(bug["auto_fix"] for bug in out["today_bugs"]), 1)
        (folder / hs.CONFIG).write_text(json.dumps({"max_bugs_per_day": "3", "cooldown_days": True}))
        self.assertEqual(hs.load_settings(self.state), ({"max_bugs_per_day": 2, "cooldown_days": 14}, [
            "config.json 的 max_bugs_per_day 要是 0 到 20 的整数，用默认值 2",
            "config.json 的 cooldown_days 要是 1 到 365 的整数，用默认值 14"]))

    def test_every_bug_to_fix_is_shown_and_first(self):
        bugs = [{"key": f"b{i}", "title": "delivery not delivered" if i < 10 else "KeyError", "hard": True,
                 "signature": "", "stack": [], "count": 20 - i} for i in range(14)]
        planned = hs.plan_auto_fix(bugs, {"paused": False, "reasons": []}, per_day=12)
        self.assertEqual([bug["key"] for bug in planned[:4]], ["b10", "b11", "b12", "b13"])


def patrol_file(date, **more):
    """A UI 巡检's JSON as scripts/daily_ui_patrol.py ``report`` writes it: two hard defects, two candidates."""
    return {"version": 1, "date": date, "generated_at": f"{date}T06:03:00+08:00",
            "matrix": {"sizes": ["1440x900", "390x844", "375x844"], "themes": ["light", "dark"],
                       "scenes": ["board", "question", "timeline"]},
            "checked": 18,
            "hard": [{"key": "ui-button-text-question", "kind": "button_text", "scene": "question",
                      "title": "长选项问题卡：按钮文字溢出（手机 390、手机 375）", "count": 1, "samples": []},
                     {"key": "ui-contrast-timeline", "kind": "contrast", "scene": "timeline",
                      "title": f"简报脉络图：深色对比度不够 {OPEN_ID}", "count": 1, "samples": []}],
            "candidates": [{"key": "ui-fix-button-text", "title": "一次修掉按钮文字溢出：长选项问题卡", "why": "凌晨实测"},
                           {"key": "ui-fix-contrast", "title": "一次修掉深色对比度不够：简报脉络图", "why": "凌晨实测"}],
            "shots": f"ui-patrol/{date}", "took_ms": 1000, "notes": [], **more}


class UiPatrolTest(StateCase):
    def setUp(self):
        super().setUp()
        self.date = hs.day_of(NOW)
        self.folder = self.state / hs.BRIEFINGS / hs.UI_PATROL

    def write(self, data):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / f"{self.date}.json").write_text(json.dumps(data, ensure_ascii=False))

    def test_no_folder_is_no_patrol_and_says_nothing(self):
        self.assertEqual(hs.ui_patrol(self.state, self.date), (None, []))

    def test_a_day_without_its_file_or_of_another_shape_is_said(self):
        self.folder.mkdir(parents=True)
        found, notes = hs.ui_patrol(self.state, self.date)
        self.assertIsNone(found)
        self.assertIn("今天没有 UI 巡检结果", notes[0])
        self.write(patrol_file("2026-01-01"))
        self.assertIn("日期不对", hs.ui_patrol(self.state, self.date)[1][0])

    def test_the_section_and_the_candidates_cleaned_and_items_of_another_shape_counted(self):
        self.write(patrol_file(self.date, hard=[*patrol_file(self.date)["hard"], {"key": "bad key", "title": "x"}, "x"]))
        (self.folder / self.date).mkdir()
        found, notes = hs.ui_patrol(self.state, self.date)
        section = found["section"]
        self.assertEqual(notes, [])
        self.assertEqual((section["at"], section["checked"], section["pages"], section["hard_total"]), ("06:03", 18, 3, 2))
        self.assertEqual(section["shots"], f"ui-patrol/{self.date}")
        self.assertNotIn(OPEN_ID, json.dumps(found, ensure_ascii=False))
        self.assertEqual(section["notes"], ["有 2 条格式不对或重复，没算进来"])
        self.assertEqual([row["key"] for row in found["candidates"]], ["ui-fix-button-text", "ui-fix-contrast"])

    def test_a_candidate_again_under_its_key_is_counted_not_kept(self):
        first = patrol_file(self.date)["candidates"]
        self.write(patrol_file(self.date, candidates=[*first, {**first[0], "title": "同名的又一条"}]))
        found, _ = hs.ui_patrol(self.state, self.date)
        self.assertEqual([row["key"] for row in found["candidates"]], ["ui-fix-button-text", "ui-fix-contrast"])
        self.assertEqual(found["section"]["notes"], ["有 1 条格式不对或重复，没算进来"])

    def test_the_screenshots_are_named_only_when_the_file_names_them_and_they_are_there(self):
        self.write(patrol_file(self.date))
        self.assertEqual(hs.ui_patrol(self.state, self.date)[0]["section"]["shots"], "")  # Not there.
        (self.folder / self.date).mkdir()
        self.write(patrol_file(self.date, checked=0, hard=[], candidates=[], shots="", notes=["自托管网页没起来"]))
        section = hs.ui_patrol(self.state, self.date)[0]["section"]
        self.assertEqual((section["checked"], section["shots"]), (0, ""))  # An empty folder of a run that failed.

    def test_full_notes_and_an_unread_ledger_still_make_a_briefing_that_parses(self):
        self.write(patrol_file(self.date, notes=["第一条", "第二条", "第三条", "第四条"]))
        found, _ = hs.ui_patrol(self.state, self.date)
        out = hs.briefing(self.scan(), hs.Ledger(loaded=False), now=NOW, patrol=found)
        notes = out["ui_patrol"]["notes"]
        self.assertEqual(len(notes), hs.UI_NOTES)
        self.assertIn("冷却记录读不出", notes[0])
        self.assertEqual(notes[-1], "另有 3 条说明没列出")
        parsed = briefings.parse({key: value for key, value in out.items() if key != "health"})
        self.assertEqual(len(parsed.ui_patrol.notes), hs.UI_NOTES)

    def test_a_candidate_of_a_proposal_s_key_is_left_out_and_said(self):
        taken = "attn-ask-wait"
        self.write(patrol_file(self.date, candidates=[{"key": taken, "title": "撞名的候选", "why": ""},
                                                      *patrol_file(self.date)["candidates"]]))
        found, _ = hs.ui_patrol(self.state, self.date)
        report = {**self.scan(), "attention": {}}
        proposal = {"key": taken, "title": "问题卡少等一会儿", "why": "近 7 天等得久"}
        with mock.patch.object(hs.attention_briefing, "summary"), \
                mock.patch.object(hs.attention_briefing, "proposals", return_value=[proposal]), \
                mock.patch.object(hs.attention_briefing, "reviewed", return_value=[]), \
                mock.patch.object(hs.attention_briefing, "as_json", return_value={"notes": []}):
            out = hs.briefing(report, now=NOW, patrol=found)
        keys = [row["key"] for row in out["today_features"]]
        self.assertEqual(keys, [taken, "ui-fix-button-text"])
        self.assertEqual([row["key"] for row in out["ui_candidates"]], ["ui-fix-contrast"])
        self.assertIn("有 1 个候选和人参与率的提案同名，没用上", out["ui_patrol"]["notes"])

    def test_the_first_candidate_goes_on_the_card_after_the_proposal_the_rest_stay_candidates(self):
        self.write(patrol_file(self.date))
        found, _ = hs.ui_patrol(self.state, self.date)
        out = hs.briefing(self.scan(), now=NOW, patrol=found)
        self.assertEqual([row["key"] for row in out["today_features"] if row["key"].startswith("ui-")], ["ui-fix-button-text"])
        self.assertEqual(out["today_features"][-1]["key"], "ui-fix-button-text")
        self.assertEqual([row["key"] for row in out["ui_candidates"]], ["ui-fix-contrast"])
        self.assertEqual(out["ui_patrol"]["hard_total"], 2)
        parsed = briefings.parse({key: value for key, value in out.items() if key != "health"})
        self.assertEqual((parsed.ui_patrol.hard_total, parsed.ui_patrol.sizes[0]), (2, "1440x900"))

    def test_a_cooling_candidate_is_left_out_and_without_the_ledger_none_goes_on_the_card(self):
        self.write(patrol_file(self.date))
        found, _ = hs.ui_patrol(self.state, self.date)
        cooled = hs.Ledger(items=(hs.Cooled(key="ui-fix-button-text", title="", status="skipped", updated_at=NOW - 60,
                                            expires_at=NOW + 86400, briefing_id="x"),))
        out = hs.briefing(self.scan(), cooled, now=NOW, patrol=found)
        self.assertEqual([row["key"] for row in out["today_features"] if row["key"].startswith("ui-")], ["ui-fix-contrast"])
        self.assertIn("ui-fix-button-text", [row["key"] for row in out["cooled"]])
        unread = hs.briefing(self.scan(), hs.Ledger(loaded=False), now=NOW, patrol=found)
        self.assertEqual([row["key"] for row in unread["ui_candidates"]], ["ui-fix-button-text", "ui-fix-contrast"])
        self.assertFalse([row for row in unread["today_features"] if row["key"].startswith("ui-")])
        self.assertIn("冷却记录读不出", unread["ui_patrol"]["notes"][0])


class SelfDriveScanTest(StateCase):
    PID = "abc123def456"

    def test_the_project_s_ledger_is_counted_only_when_a_project_is_named(self):
        (self.state / "projects").mkdir()
        (self.state / "projects" / f"{self.PID}.json").write_text(json.dumps({"lead_topic_id": "a1" * 32, "threads": []}))
        self.assertNotIn("self_drive", self.scan())
        report = hs.scan(hs.Places(state_dir=self.state, data_home=self.home, project_id=self.PID), now=NOW)
        self.assertTrue(report["self_drive"]["project_known"])
        self.assertIn("self_drive", report["took_ms"])
        out = hs.briefing(report, now=NOW)
        self.assertEqual(set(out["self_drive"]), {"last7", "prev7", "notes"})
        self.assertNotIn("from", out["self_drive"]["last7"])
        parsed = briefings.parse({key: value for key, value in out.items() if key != "health"})
        self.assertIsNotNone(parsed.self_drive)
        self.assertEqual(out["repeats"], report["repeats"])  # 返工与重跑 goes on from the scan to the day's card.
        self.assertIsNotNone(parsed.repeats)

    def test_a_project_it_cannot_find_leaves_the_ledger_out_and_says_why(self):
        report = hs.scan(hs.Places(state_dir=self.state, data_home=self.home, project_id="gone12"), now=NOW)
        self.assertNotIn("self_drive", hs.briefing(report, now=NOW))
        self.assertIn("自驱账：日报配置里的专项记录读不到，自驱账没有算", report["notes"])

    def test_config_names_the_project_when_it_has_a_project_id_s_shape(self):
        self.assertEqual(hs.project_of(self.state), "")
        (self.state / hs.BRIEFINGS).mkdir()
        for value, want in ((self.PID, self.PID), ("../etc", ""), (12, "")):
            (self.state / hs.BRIEFINGS / hs.CONFIG).write_text(json.dumps({"chat_id": "oc_x", "project_id": value}))
            self.assertEqual(hs.project_of(self.state), want)


class ScriptTest(StateCase):
    def test_it_writes_the_briefing_where_asked_and_nothing_else(self):
        self.job("1.json", record(1, status="failed", failure_code="protocol_error"))
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        out = self.root / "out" / "today.json"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = script.main(["--state-dir", str(self.state), "--data-home", str(self.home), "--out", str(out),
                                "--fixed-today", "2"])
        self.assertEqual(code, 0)
        briefing = json.loads(out.read_text())
        self.assertEqual(briefing["today_bugs"][0]["key"], "job-protocol_error")
        self.assertEqual(briefing["today_bugs"][0]["why_not"], "今天自动修已满 2 个")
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

    def test_the_data_home_is_the_one_the_state_directory_sits_in(self):
        (self.root / "bridge-services").mkdir()
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.root / "elsewhere")}):
            self.assertEqual(script.data_home_of(self.state), self.root.resolve())
        self.assertIsNone(script.data_home_of(self.root / "bridge-services" / "a" / "b" / "state"))

    def test_wrong_numbers_are_refused(self):
        for args in (["--hours", "nan"], ["--hours", "0"], ["--seconds", "inf"], ["--fixed-today", "-1"]):
            with self.subTest(args), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                script.main(["--state-dir", str(self.state), *args])


if __name__ == "__main__":
    unittest.main()
