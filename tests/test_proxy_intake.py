"""Core-only behavior tests for app/proxy/proxy_intake.py (runs without external proxy_sender extensions)."""
from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app.proxy import proxy_intake as intake_module
from covey.core import health_scan


class SecretChatCooldownTest(unittest.TestCase):
    def _make_intake(self):
        logs = []
        proxy = SimpleNamespace(
            runtime=SimpleNamespace(shutdown=threading.Event(), log=logs.append),
            wake=threading.Event(),
            web=SimpleNamespace(chat_messages=mock.Mock(return_value=[])),
        )
        return intake_module.ProxyIntake(proxy), logs

    def test_secret_chat_231203_backs_off_2m_to_15m_evicts_hot_slot_and_skips_search(self):
        intake, logs = self._make_intake()
        secret_group = {"key": "group:oc_secret", "kind": "group", "target": "oc_secret",
                        "chat_id": "oc_secret", "since": 0}
        normal_group = {"key": "group:oc_ok", "kind": "group", "target": "oc_ok",
                        "chat_id": "oc_ok", "since": 0}
        settings = {"user_profile": "me", "owner_user_id": "ou_me"}
        src = intake_module.list_source(secret_group)
        now = [1000.0]
        fake_time = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        err_231203 = RuntimeError('lark-cli rc=1 {"code": 231203, "msg": "secret chat not supported"}')

        intake.active[secret_group["key"]] = now[0]
        expected_waits = [120, 240, 480, 900, 900]
        with mock.patch.object(intake_module, "time", fake_time):
            for idx, wait in enumerate(expected_waits, 1):
                got = intake.guarded(src, mock.Mock(side_effect=err_231203), [], contact_key=secret_group["key"])
                self.assertEqual(got, [])
                count, until = intake.failures[src]
                self.assertEqual(count, idx)
                self.assertAlmostEqual(until - now[0], wait, places=1)
                self.assertNotIn(secret_group["key"], intake.active)
                intake.mark_active(secret_group["key"], now[0])
                self.assertNotIn(secret_group["key"], intake.active)
                self.assertFalse(intake.due(secret_group, now[0] + wait - 1))

                search_args = []
                with mock.patch.object(intake, "messages", side_effect=lambda profile, *args: search_args.append(args) or []):
                    intake.search(settings, [secret_group, normal_group])
                group_calls = [args for args in search_args if "--chat-id" in args]
                self.assertEqual(len(group_calls), 1)
                self.assertEqual(group_calls[0][group_calls[0].index("--chat-id") + 1], "oc_ok")
                now[0] += wait + 1

            self.assertEqual(sum("231203" in line or "proxy take-in failed" in line for line in logs), 1)

            # Recovery clears cooldown and restores hot-slot eligibility.
            intake.guarded(src, lambda: [], [], contact_key=secret_group["key"])
            self.assertNotIn(src, intake.failures)
            intake.mark_active(secret_group["key"], now[0])
            self.assertIn(secret_group["key"], intake.active)

    def test_non_231203_error_keeps_standard_10s_backoff(self):
        intake, _ = self._make_intake()
        group = {"key": "group:oc_rate", "kind": "group", "target": "oc_rate", "chat_id": "oc_rate"}
        src = intake_module.list_source(group)
        now = [2000.0]
        fake_time = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        with mock.patch.object(intake_module, "time", fake_time):
            intake.guarded(src, mock.Mock(side_effect=RuntimeError("HTTP 429: 99991400")), [], contact_key=group["key"])
            self.assertEqual(intake.failures[src], (1, 2000.0 + intake_module.BACKOFF_FIRST))

    def test_due_enforces_exact_interval_without_early_lead_and_listen_reads_contacts_readonly(self):
        intake, _ = self._make_intake()
        contact = {"key": "p2p:ou_a", "kind": "p2p", "target": "ou_a", "chat_id": "oc_a", "since": 0}
        now = [1000.0]
        fake_time = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        intake.listed_at[contact["key"]] = 1000.0
        with mock.patch.object(intake_module, "time", fake_time):
            # Inactive chat waits the full LIST_SECONDS (3 s), never firing 0.5 s early.
            self.assertFalse(intake.due(contact, 1002.6))
            self.assertFalse(intake.due(contact, 1002.99))
            self.assertTrue(intake.due(contact, 1003.0))
            # Active chat waits the full ACTIVE_LIST_SECONDS (2 s), never firing 0.5 s early.
            intake.mark_active(contact["key"], now[0])
            self.assertFalse(intake.due(contact, 1001.6))
            self.assertFalse(intake.due(contact, 1001.99))
            self.assertTrue(intake.due(contact, 1002.0))
        ctx = SimpleNamespace(state_dir="/tmp/unused")
        with mock.patch.object(intake_module.records, "read_contacts", return_value=[]) as read_contacts:
            intake.listen_once(ctx, {"owner_user_id": "ou_me"}, search=False)
        read_contacts.assert_called_once_with("/tmp/unused", readonly=True)


# What lark-cli printed for a 9499 on the search (bridge.log), the log id made up.
RATE_LIMIT_ERR = RuntimeError('"invalid_parameters", "code": 9499, "message": "too many request", '
                              '"log_id": "20260101000000AAAA0000000000000000"')
SETTINGS = {"user_profile": "me", "owner_user_id": "ou_me"}
PERSON = {"key": "p2p:ou_a", "kind": "p2p", "target": "ou_a", "since": 0}
GROUP = {"key": "group:oc_g", "kind": "group", "target": "oc_g", "chat_id": "oc_g", "since": 0}


def raises(exc):
    return mock.Mock(side_effect=exc)


class RateLimitBackoffTest(unittest.TestCase):
    """Feishu 9499 on the search: 2m -> 10m with jitter, fewer pages, logs graded, nothing lost; lists staggered."""

    def setUp(self):
        self.logs = []
        self.runtime = SimpleNamespace(shutdown=threading.Event(), log=self.logs.append)
        proxy = SimpleNamespace(runtime=self.runtime, wake=threading.Event(),
                                web=SimpleNamespace(chat_messages=mock.Mock(return_value=[])))
        self.intake = intake_module.ProxyIntake(proxy)
        self.now = 1_797_000_000.0
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now)
        for name, value in (("time", clock), ("random", SimpleNamespace(uniform=lambda low, high: 1.0))):
            patcher = mock.patch.object(intake_module, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def failed_lines(self):
        return [line for line in self.logs if "proxy take-in failed" in line]

    def health_scan_errors(self):
        """The error signatures the daily health scan finds in the lines logged so far."""
        scan = health_scan.LogErrors(since=0)
        for idx, line in enumerate(self.logs):
            scan.line(f"[2026-12-18T11:{idx // 60:02d}:{idx % 60:02d}.000+08:00] {line}")
        return [row["signature"] for row in scan.rows()]

    def search_pages(self):
        """The --page-limit of each call of one search read through ``guarded`` (no messages found)."""
        calls = []
        with mock.patch.object(intake_module, "user_cli",
                               side_effect=lambda profile, *args, **kw: calls.append(args) or {"data": {"messages": []}}):
            self.intake.guarded("search", lambda: self.intake.search(SETTINGS, [PERSON, GROUP]), [])
        return [args[args.index("--page-limit") + 1] for args in calls]

    def test_rate_limit_error_is_code_9499_with_its_message_only(self):
        for text in (str(RATE_LIMIT_ERR), "lark-cli rc=1 code=9499 msg=Too Many Request",
                     '{"message":"too many request","code":9499}'):
            self.assertTrue(intake_module.is_rate_limit_error(RuntimeError(text)), text)
        for text in ('{"code": 9499, "message": "Bad Request"}', '"invalid_parameters", "code": 9499, "message": '
                     '"invalid chat_id"', "lark-cli rc=1 code=9499", "too many request", "HTTP 429: 99991400",
                     "429 Too Many Requests", '{"code": 231203}', '"log_id": "2026A9499B", "too many request"',
                     '{"code": 94990, "message": "too many request"}', "lark-cli rc=-15", "timed out"):
            self.assertFalse(intake_module.is_rate_limit_error(RuntimeError(text)), text)

    def test_9499_bad_request_backs_off_as_any_error_not_as_a_rate_limit(self):
        bad_request = RuntimeError('"invalid_parameters", "code": 9499, "message": "Bad Request"')
        self.intake.guarded("search", raises(bad_request), [])
        self.assertEqual(self.intake.failures["search"], (1, self.now + intake_module.BACKOFF_FIRST))
        self.assertIsNone(self.intake.throttled_until)
        [failed] = self.logs
        self.assertTrue(failed.startswith("proxy take-in failed source=search: RuntimeError:"), failed)

    def test_search_9499_backs_off_2_4_8_10_minutes_within_15_percent(self):
        for idx, step in enumerate((120, 240, 480, 600, 600), 1):
            self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.assertEqual(self.intake.failures["search"], (idx, self.now + step))
            self.now += step
        for low_high, wait in ((min, 102), (max, 138)):
            intake = intake_module.ProxyIntake(self.intake.proxy)
            with mock.patch.object(intake_module, "random", SimpleNamespace(uniform=lambda lo, hi: low_high(lo, hi))):
                intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.assertEqual(intake.failures["search"], (1, self.now + wait))
        uniform = mock.Mock(return_value=1.0)
        with mock.patch.object(intake_module, "random", SimpleNamespace(uniform=uniform)):
            intake_module.ProxyIntake(self.intake.proxy).guarded("search", raises(RATE_LIMIT_ERR), [])
        (low, high), _ = uniform.call_args
        self.assertAlmostEqual(low, 0.85)
        self.assertAlmostEqual(high, 1.15)

    def test_list_9499_and_other_errors_keep_their_backoff_and_all_pages(self):
        source = intake_module.list_source(GROUP)
        self.intake.guarded(source, raises(RATE_LIMIT_ERR), [], contact_key=GROUP["key"])
        self.assertEqual(self.intake.failures[source], (1, self.now + intake_module.BACKOFF_FIRST))
        self.now += intake_module.BACKOFF_FIRST
        self.intake.guarded(source, raises(RATE_LIMIT_ERR), [], contact_key=GROUP["key"])
        self.assertEqual(self.intake.failures[source], (2, self.now + 2 * intake_module.BACKOFF_FIRST))
        self.intake.guarded("search", raises(RuntimeError("lark-cli rc=1 timed out")), [])
        self.assertEqual(self.intake.failures["search"], (1, self.now + intake_module.BACKOFF_FIRST))
        self.assertIsNone(self.intake.throttled_until)
        self.now += intake_module.BACKOFF_FIRST
        self.assertEqual(self.search_pages(), ["4", "4"])

    def test_search_reads_2_pages_for_10_minutes_and_3_good_searches_in_a_row(self):
        self.assertEqual(self.search_pages(), ["4", "4"])
        hit = self.now
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        for offset in (120, 180, 240, 599):  # Three good searches, inside the window: still 2 pages.
            self.now = hit + offset
            self.assertEqual(self.search_pages(), ["2", "2"], offset)
        self.now = hit + 600
        self.assertEqual(self.search_pages(), ["4", "4"])
        self.assertIn("proxy search reads 4 pages again after a rate limit", self.logs)

        hit = self.now
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        self.now = hit + 120
        self.assertEqual(self.search_pages(), ["2", "2"])
        self.now = hit + 180  # Any failure breaks the good searches in a row.
        self.intake.guarded("search", raises(RuntimeError("lark-cli rc=1 timed out")), [])
        for offset in (600, 660, 720):  # Past the window, but not yet 3 good searches in a row.
            self.now = hit + offset
            self.assertEqual(self.search_pages(), ["2", "2"], offset)
        self.now = hit + 780
        self.assertEqual(self.search_pages(), ["4", "4"])

    def test_pages_come_back_only_once_a_search_on_all_of_them_reads(self):
        hit = self.now
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        for offset in (120, 180, 240):
            self.now = hit + offset
            self.assertEqual(self.search_pages(), ["2", "2"])
        self.now = hit + 600
        self.logs.clear()
        calls = []

        def timed_out(profile, *args, **kw):
            calls.append(args)
            raise RuntimeError("lark-cli rc=1 timed out")

        with mock.patch.object(intake_module, "user_cli", side_effect=timed_out):
            self.intake.guarded("search", lambda: self.intake.search(SETTINGS, [PERSON]), [])
        self.assertEqual([args[args.index("--page-limit") + 1] for args in calls], ["4"])
        [failed] = self.logs  # No "4 pages again" before the failure.
        self.assertIn("proxy take-in failed source=search: RuntimeError: lark-cli rc=1 timed out", failed)
        self.assertIsNotNone(self.intake.throttled_until)
        for offset in (610, 670, 730):  # The failure broke the good searches in a row: 2 pages, 3 more times.
            self.now = hit + offset
            self.assertEqual(self.search_pages(), ["2", "2"], offset)
        self.now = hit + 790
        self.assertEqual(self.search_pages(), ["4", "4"])
        self.assertEqual(self.logs[-1], "proxy search reads 4 pages again after a rate limit")
        self.assertIsNone(self.intake.throttled_until)

    def test_one_9499_is_a_note_the_second_in_a_row_a_failure_other_errors_at_once(self):
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        self.assertEqual(self.logs, ["proxy take-in rate-limited source=search (Feishu 9499); read again in 120s"])
        self.now += 120
        self.intake.guarded("search", lambda: [], [])
        self.assertEqual(self.failed_lines(), [])
        self.assertEqual(self.logs[-1], "proxy take-in reads again source=search after a rate limit")

        for step in (120, 240, 480):
            self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.now += step
        [failed] = self.failed_lines()
        self.assertIn("proxy take-in failed source=search (rate limit 9499, 2 in a row): RuntimeError:", failed)
        self.assertIn("tried again in 240s", failed)
        self.intake.guarded("search", lambda: [], [])
        self.assertEqual(self.logs[-1], "proxy take-in reads again source=search after 3 failure(s)")

        self.logs.clear()
        source = intake_module.list_source(GROUP)
        self.intake.guarded(source, raises(RATE_LIMIT_ERR), [], contact_key=GROUP["key"])
        self.now += intake_module.BACKOFF_FIRST
        self.intake.guarded(source, raises(RuntimeError("lark-cli rc=1 auth: token expired")), [],
                            contact_key=GROUP["key"])
        self.assertIn("rate-limited source=" + source, self.logs[0])
        [failed] = self.failed_lines()
        self.assertIn(f"proxy take-in failed source={source}: RuntimeError: lark-cli rc=1 auth: token expired", failed)

        self.logs.clear()
        self.intake.guarded("other", raises(RuntimeError("lark-cli rc=1 timed out")), [])
        self.now += intake_module.BACKOFF_FIRST
        self.intake.guarded("other", raises(RATE_LIMIT_ERR), [])
        self.assertEqual(len(self.logs), 1)
        self.assertIn("proxy take-in failed source=other: RuntimeError: lark-cli rc=1 timed out", self.logs[0])

    def test_a_first_9499_with_a_wait_past_the_alert_line_is_a_failure_at_once(self):
        with mock.patch.object(intake_module, "SEARCH_RATE_LIMIT_BACKOFF", (400, 800)):
            self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.now += 400
            self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.now += 800
            self.intake.guarded("search", lambda: [], [])
        failed, recovered = self.logs
        self.assertIn("proxy take-in failed source=search (rate limit 9499, 1 in a row)", failed)
        self.assertIn("tried again in 400s", failed)
        self.assertEqual(recovered, "proxy take-in reads again source=search after 2 failure(s)")

    def test_health_scan_finds_no_error_in_a_lone_9499_and_catches_two_in_a_row(self):
        source = intake_module.list_source(GROUP)
        self.intake.guarded(source, raises(RATE_LIMIT_ERR), [], contact_key=GROUP["key"])
        hit = self.now
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        self.now += intake_module.BACKOFF_FIRST
        self.intake.guarded(source, lambda: [], [], contact_key=GROUP["key"])
        for offset in (120, 180, 240, 600):  # Back on, then 4 pages again.
            self.now = hit + offset
            self.search_pages()
        for kind in ("proxy take-in rate-limited source=search", "proxy take-in rate-limited source=list",
                     "proxy take-in reads again source=search after a rate limit",
                     "proxy take-in reads again source=list", "proxy search reads 4 pages again"):
            self.assertTrue(any(line.startswith(kind) for line in self.logs), kind)
        self.assertEqual(self.health_scan_errors(), [])

        self.logs.clear()
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        self.now += 120
        self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
        self.now += 240
        self.intake.guarded("search", lambda: [], [])
        found = self.health_scan_errors()
        self.assertEqual(len(found), 2, found)  # The scan writes numbers as N.
        self.assertTrue(found[0].startswith("proxy take-in failed source=search (rate limit N, N in a row)"), found)
        self.assertEqual(found[1], "proxy take-in reads again source=search after N failure(s)")

    def test_search_after_rate_limits_reaches_back_to_its_last_good_read_and_loses_nothing(self):
        base = self.now
        self.assertEqual(self.search_pages(), ["4", "4"])
        for step in (120, 240, 480, 600):  # 24 minutes without a search, longer than LOOKBACK.
            self.intake.guarded("search", raises(RATE_LIMIT_ERR), [])
            self.assertEqual(self.intake.read_ok["search"], base)
            self.now += step
        sent = time.strftime("%Y-%m-%d %H:%M", time.localtime(base + 300))
        gap = {"message_id": "om_gap", "chat_type": "p2p", "create_time": sent, "msg_type": "text",
               "content": '{"text":"hi"}', "sender": {"id": "ou_a"}}
        calls = []
        with mock.patch.object(intake_module, "user_cli",
                               side_effect=lambda profile, *args, **kw: calls.append(args) or {"data": {"messages": [gap]}}):
            found = self.intake.guarded("search", lambda: self.intake.search(SETTINGS, [PERSON]), [])
        self.intake.hand_over(SETTINGS, [PERSON], found)
        [args] = calls
        self.assertEqual(args[args.index("--start") + 1], intake_module.iso(base - 60))
        self.assertEqual(args[args.index("--page-limit") + 1], "2")
        self.assertEqual([m["id"] for m in self.intake.drain_inbox()[PERSON["key"]]], ["om_gap"])
        self.assertEqual(self.intake.read_ok["search"], self.now)

    def test_listen_searches_as_soon_as_its_backoff_ends_not_on_the_next_whole_minute(self):
        """lark-cli takes half a second to answer the 9499; the next search comes the first round after the wait
        (120 s ±15%), then every SEARCH_SECONDS again; no round in between searches."""
        base, end = self.now, self.now + 200
        self.intake.proxy.settings = lambda ctx: {**SETTINGS, "enabled": True}

        def wait(seconds):
            self.now += seconds
            return self.now >= end

        self.runtime.shutdown = mock.Mock(is_set=mock.Mock(return_value=False), wait=mock.Mock(side_effect=wait))
        for factor, second in ((1.0, 121), (0.85, 103), (1.15, 139)):
            self.now, searches = base, []
            intake = intake_module.ProxyIntake(self.intake.proxy)

            def listen_once(ctx, settings, search):
                if search:
                    searches.append(self.now - base)
                    self.now += 0.5
                    intake.guarded("search", raises(RATE_LIMIT_ERR) if len(searches) == 1 else (lambda: []), [])

            with mock.patch.object(intake_module, "random", SimpleNamespace(uniform=lambda low, high: factor)), \
                    mock.patch.object(intake, "listen_once", side_effect=listen_once):
                intake.listen(SimpleNamespace(state_dir="/tmp/unused"))
            self.assertEqual(searches, [0, second, second + intake_module.SEARCH_SECONDS], factor)

    def test_round_starting_the_search_lists_half_a_round_later_and_half_as_many(self):
        groups = [{"key": f"group:oc_{i}", "kind": "group", "target": f"oc_{i}", "chat_id": f"oc_{i}", "since": 0}
                  for i in range(6)]
        events, lock = [], threading.Lock()

        def note(event):
            with lock:
                events.append(event)

        self.runtime.shutdown = mock.Mock(is_set=mock.Mock(return_value=False),
                                          wait=mock.Mock(side_effect=lambda seconds: note(("wait", seconds)) or False))
        ctx = SimpleNamespace(state_dir="/tmp/unused")
        with mock.patch.object(intake_module.records, "read_contacts", return_value=groups), \
                mock.patch.object(self.intake, "list_chat", side_effect=lambda settings, c: note(("list", c["key"])) or []), \
                mock.patch.object(self.intake, "search", return_value=[]) as search:
            self.intake.listen_once(ctx, SETTINGS, search=True)
            self.intake.searching.join(5)
            self.assertEqual(events[0], ("wait", intake_module.ROUND_SECONDS / 2))
            self.assertEqual(sorted(e[1] for e in events[1:]), ["group:oc_0", "group:oc_1"])
            search.assert_called_once()

            events.clear()
            self.now += intake_module.LIST_SECONDS
            self.intake.listen_once(ctx, SETTINGS, search=False)
            self.assertEqual(sorted(e[1] for e in events), [f"group:oc_{i}" for i in range(2, 6)])

            # The Bridge stopping during the half round: the round lists nothing.
            events.clear()
            self.now += intake_module.LIST_SECONDS
            self.runtime.shutdown.wait.side_effect = lambda seconds: note(("wait", seconds)) or True
            self.intake.listen_once(ctx, SETTINGS, search=True)
            self.intake.searching.join(5)
            self.assertEqual(events, [("wait", intake_module.ROUND_SECONDS / 2)])
            self.assertEqual(search.call_count, 2)


if __name__ == "__main__":
    unittest.main()
