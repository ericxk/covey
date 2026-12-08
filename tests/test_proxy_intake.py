"""Core-only behavior tests for app/proxy/proxy_intake.py (runs without external proxy_sender extensions)."""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app.proxy import proxy_intake as intake_module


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


if __name__ == "__main__":
    unittest.main()
