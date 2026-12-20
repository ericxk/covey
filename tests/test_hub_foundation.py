"""Unit tests for covey.hub configuration, protocol contract and repo-level hub guardrails."""
from __future__ import annotations

import io
import os
import re
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from covey.core import env as cenv
from covey.core import extensions, switches, web_sync
from covey.hub import config as hub_config
from covey.hub import protocol as hub_protocol
from covey.service import manager

REPO = Path(__file__).resolve().parents[1]


class HubConfigTest(unittest.TestCase):
    def test_defaults_and_valid_values(self):
        cfg = hub_config.load_config({})
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.port, 18650)
        self.assertEqual(cfg.public_names, ())
        self.assertEqual(cfg.public_port, 18443)
        self.assertEqual(cfg.bind, "0.0.0.0")
        self.assertEqual((cfg.tls_cert, cfg.tls_key), ("", ""))
        self.assertFalse(cfg.public_enabled)
        self.assertFalse(cfg.own_tls_enabled)
        self.assertEqual(cfg.public_error, "")

        env = {
            "COVEY_HUB_PORT": "18660",
            "COVEY_HUB_PUBLIC": "hub.example.com, 2001:db8::1, hub.example.com",
            "COVEY_HUB_PUBLIC_PORT": "18453",
            "COVEY_HUB_BIND": "::",
            "COVEY_HUB_TLS_CERT": "/absolute/cert.pem",
            "COVEY_HUB_TLS_KEY": "/absolute/key.pem",
        }
        parsed = hub_config.load_config(env)
        self.assertEqual(parsed.port, 18660)
        self.assertEqual(parsed.public_names, ("hub.example.com", "2001:db8::1"))
        self.assertEqual(parsed.public_port, 18453)
        self.assertEqual(parsed.bind, "::")
        self.assertEqual((parsed.tls_cert, parsed.tls_key), ("/absolute/cert.pem", "/absolute/key.pem"))
        self.assertTrue(parsed.public_enabled)
        self.assertTrue(parsed.own_tls_enabled)
        self.assertEqual(parsed.public_error, "")

    def test_invalid_inputs_fall_back_cleanly(self):
        env = {
            "COVEY_HUB_PORT": "70000",
            "COVEY_HUB_PUBLIC": "ok.example.com, [2001:db8::1], bad host",
            "COVEY_HUB_PUBLIC_PORT": "0",
            "COVEY_HUB_BIND": "not-an-ip",
            "COVEY_HUB_TLS_CERT": "relative/cert.pem",
            "COVEY_HUB_TLS_KEY": "/absolute/key.pem",
        }
        cfg = hub_config.load_config(env)
        self.assertEqual(cfg.port, 18650)
        self.assertEqual(cfg.public_names, ())
        self.assertIn("公网地址不合法", cfg.public_error)
        self.assertEqual(cfg.public_port, 18443)
        self.assertEqual(cfg.bind, "0.0.0.0")
        self.assertEqual((cfg.tls_cert, cfg.tls_key), ("", ""))

    def test_manifest_canonical_spellings_and_guardrails(self):
        self.assertIn("HUB", cenv.BORN_NEW)
        self.assertEqual(hub_config.port_of({"LARK_BRIDGE_HUB_PORT": "19000"}), 19000)
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"LARK_BRIDGE_HUB_PORT": "19000"}, clear=True), redirect_stderr(stderr):
            self.assertEqual(hub_config.port_of(), 19000)
        self.assertEqual(stderr.getvalue(), "")

        for key in ("COVEY_HUB_PORT", "COVEY_HUB_PUBLIC", "COVEY_HUB_PUBLIC_PORT",
                    "COVEY_HUB_BIND", "COVEY_HUB_TLS_CERT"):
            self.assertIn(key, switches.KNOWN)
            self.assertTrue(manager.persistable(key))
        self.assertNotIn("COVEY_HUB_TLS_KEY", switches.KNOWN)
        self.assertTrue(manager.persistable("COVEY_HUB_TLS_KEY"))
        self.assertTrue(manager.persistable("LARK_BRIDGE_HUB_TLS_KEY"))
        self.assertIn("hub_tunnel", extensions.HOOK_NAMES)

    def test_url_host_and_directories(self):
        self.assertEqual(hub_config.url_host("2001:db8::1"), "[2001:db8::1]")
        self.assertEqual(hub_config.url_host("hub.example.com"), "hub.example.com")
        self.assertEqual(hub_config.hub_dir("/absolute/data"), Path("/absolute/data/hub"))
        self.assertEqual(hub_config.blobs_dir("/absolute/data"), Path("/absolute/data/blobs"))


class HubProtocolTest(unittest.TestCase):
    def test_canonical_write_ops_cover_all_legacy_kinds(self):
        self.assertEqual(len(hub_protocol.WRITE_OPS), 39)
        self.assertEqual(len(hub_protocol.WRITE_OP_SET), 39)
        self.assertEqual(hub_protocol.SESSION_COOKIE, "covey_hub_session")
        self.assertEqual(hub_protocol.CLIENT_OP_SCOPE, "web_op")
        self.assertTrue(hub_protocol.is_write_op("room_read"))
        self.assertFalse(hub_protocol.is_write_op("steps_fetch"))

        mapped = set(hub_protocol.LEGACY_WRITE_OP_MAP)
        retired = set(hub_protocol.LEGACY_READ_OR_AUTH_KINDS)
        self.assertEqual(mapped & retired, set())
        self.assertEqual(mapped | retired, set(web_sync.KINDS))
        self.assertEqual(set(hub_protocol.LEGACY_WRITE_OP_MAP.values()) | {"room_read"}, hub_protocol.WRITE_OP_SET)

    def test_v2_typescript_protocol_stays_in_sync_with_python_contract(self):
        ts_path = REPO / "web" / "v2" / "src" / "shared" / "protocol.ts"
        self.assertTrue(ts_path.is_file(), "web/v2/src/shared/protocol.ts must exist")
        source = ts_path.read_text(encoding="utf-8")
        ops_match = re.search(r"export const HUB_WRITE_OPS\s*=\s*\[(.*?)\]\s*as const", source, re.S)
        self.assertIsNotNone(ops_match, "HUB_WRITE_OPS tuple missing in web/v2/src/shared/protocol.ts")
        ts_ops = tuple(re.findall(r"'([a-z0-9_]+)'", ops_match.group(1)))
        self.assertEqual(ts_ops, hub_protocol.WRITE_OPS)

        err_match = re.search(r"export const HUB_ERROR_CODES\s*=\s*\[(.*?)\]\s*as const", source, re.S)
        self.assertIsNotNone(err_match, "HUB_ERROR_CODES tuple missing in web/v2/src/shared/protocol.ts")
        ts_errors = tuple(re.findall(r"'([a-z0-9_]+)'", err_match.group(1)))
        self.assertEqual(ts_errors, hub_protocol.ERROR_CODES)
        self.assertIn(f"SESSION_COOKIE = '{hub_protocol.SESSION_COOKIE}'", source)


if __name__ == "__main__":
    unittest.main()
