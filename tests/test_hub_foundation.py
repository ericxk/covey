"""Unit tests for covey.hub configuration, protocol contract and repo-level hub guardrails."""
from __future__ import annotations

import dataclasses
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
from covey.hub import page_inbox as hub_page_inbox
from covey.hub import protocol as hub_protocol
from covey.hub import read_views as hub_read_views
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

        def ts_tuple(const_name: str) -> tuple[str, ...]:
            match = re.search(rf"export const {const_name}\s*=\s*\[(.*?)\]\s*as const", source, re.S)
            self.assertIsNotNone(match, f"{const_name} tuple missing in web/v2/src/shared/protocol.ts")
            return tuple(re.findall(r"'([a-z0-9_]+)'", match.group(1)))

        self.assertEqual(ts_tuple("HUB_WRITE_OPS"), hub_protocol.WRITE_OPS)
        self.assertEqual(ts_tuple("HUB_ERROR_CODES"), hub_protocol.ERROR_CODES)
        self.assertEqual(ts_tuple("WS_ENTITY_TYPES"), hub_protocol.WS_ENTITY_TYPES)
        self.assertEqual(ts_tuple("WS_RESYNC_REASONS"), hub_protocol.WS_RESYNC_REASONS)
        self.assertEqual(set(ts_tuple("STEP1_WRITE_OPS")), set(hub_page_inbox.ALLOWED_KINDS))

        def ts_union_tags(type_name: str) -> tuple[str, ...]:
            match = re.search(rf"export type {type_name}\s*=(.*?);\s*(?:\nexport|\Z)", source, re.S)
            self.assertIsNotNone(match, f"{type_name} union missing in web/v2/src/shared/protocol.ts")
            return tuple(re.findall(r"\bt:\s*'([a-z0-9_]+)'", match.group(1)))

        ts_client_frames = ts_union_tags("WsClientFrame")
        ts_server_frames = ts_union_tags("WsServerFrame")
        self.assertEqual(len(ts_client_frames), len(set(ts_client_frames)))
        self.assertEqual(len(ts_server_frames), len(set(ts_server_frames)))
        self.assertEqual(set(ts_client_frames), set(hub_protocol.WS_CLIENT_FRAMES))
        self.assertEqual(set(ts_server_frames), set(hub_protocol.WS_SERVER_FRAMES))

        bridge_frame = re.search(r"t:\s*'bridge';(.*?)\}", source, re.S)
        self.assertIsNotNone(bridge_frame, "bridge WsServerFrame variant missing in web/v2/src/shared/protocol.ts")
        ts_bridge_fields = set(re.findall(r"\b([a-z_]+)\??:", bridge_frame.group(1))) - {"bot_id"}
        py_bridge_fields = set(hub_read_views.bridge_status_from_kv(None).keys())
        self.assertEqual(ts_bridge_fields, py_bridge_fields)

        for name in ("API_VERSION", "WS_CLOSE_GOING_AWAY", "WS_CLOSE_SLOW_CONSUMER",
                     "WS_CLOSE_REPLACED", "WS_CLOSE_SSO_EXPIRED"):
            expected = getattr(hub_protocol, name)
            self.assertIn(f"export const {name} = {expected} as const;", source)

        for name in ("API_PREFIX", "SESSION_COOKIE", "CSRF_HEADER", "CSRF_VALUE",
                     "OP_ID_HEADER", "CLIENT_OP_SCOPE"):
            expected = getattr(hub_protocol, name)
            self.assertIn(f"export const {name} = '{expected}' as const;", source)

        # ApiError and ApiErrorDetail must match HubApiError's nested detail structure in protocol.ts.
        self.assertTrue(hasattr(hub_protocol, "ApiErrorDetail"), "ApiErrorDetail dataclass missing in protocol.py")
        err_fields = tuple(f.name for f in dataclasses.fields(hub_protocol.ApiError))
        detail_fields = tuple(f.name for f in dataclasses.fields(hub_protocol.ApiErrorDetail))
        self.assertEqual(err_fields, ("code", "message", "detail"))
        self.assertEqual(detail_fields, ("reason", "generation", "min_seq", "head_seq"))

        err_iface = re.search(r"export interface HubApiError\s*\{(.*?)\n\}", source, re.S)
        self.assertIsNotNone(err_iface, "HubApiError interface missing in protocol.ts")
        iface_body = err_iface.group(1)
        for field_name in ("code:", "message:", "detail?:"):
            self.assertIn(field_name, iface_body)
        detail_block = re.search(r"detail\?:\s*\{(.*?)\}", iface_body, re.S)
        self.assertIsNotNone(detail_block, "HubApiError.detail nested block missing in protocol.ts")
        for field_name in ("reason?:", "generation?:", "min_seq?:", "head_seq?:"):
            self.assertIn(field_name, detail_block.group(1))

        sample = hub_protocol.ApiError(
            code="cursor_expired",
            message="resync",
            detail=hub_protocol.ApiErrorDetail(reason="cursor_expired", generation="g1", min_seq=10, head_seq=42),
        )
        self.assertEqual(sample.detail.head_seq, 42)


if __name__ == "__main__":
    unittest.main()
