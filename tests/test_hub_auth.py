"""Unit tests for 0600 atomic JSON auth store, cookie/CSRF/Origin guards, Ed25519 tunnel verifier and Web Push."""
from __future__ import annotations

import asyncio
import base64
import errno
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.core import browser_client
from covey.hub import auth, auth_store, config as hub_config, http_proto, passkey, server as hub_server, webpush

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


def _make_ed25519_assertion(private_key, kid: str, payload: dict) -> str:
    full = {"typ": auth.TUNNEL_ASSERTION_TYP, "aud": auth.TUNNEL_ASSERTION_AUD, **payload}
    payload_b64 = (
        base64.urlsafe_b64encode(json.dumps(full, separators=(",", ":")).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    signing_input = f"{kid}.{payload_b64}".encode("ascii")
    sig = private_key.sign(signing_input)
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{kid}.{payload_b64}.{sig_b64}"


def _make_raw_ed25519_assertion(private_key, kid: str, raw_json: bytes) -> str:
    payload_b64 = base64.urlsafe_b64encode(raw_json).rstrip(b"=").decode("ascii")
    signing_input = f"{kid}.{payload_b64}".encode("ascii")
    sig = private_key.sign(signing_input)
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{kid}.{payload_b64}.{sig_b64}"


def _make_request(
    method: str,
    path: str,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    via_tunnel: bool = False,
    is_https: bool = False,
) -> http_proto.HttpRequest:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    hdr_pairs = tuple((k.lower(), v) for k, v in (headers or {}).items())
    return http_proto.HttpRequest(
        method=method,
        target=path,
        path=path.split("?", 1)[0],
        query=(),
        version="HTTP/1.1",
        headers=hdr_pairs,
        body=raw_body,
        peer="127.0.0.1:50000",
        via_tunnel=via_tunnel,
        is_https=is_https,
    )


async def _unix_http_request(sock_path: Path, raw_http: bytes) -> tuple[int, dict[str, str], bytes]:
    with browser_client.short(sock_path) as addr:
        reader, writer = await asyncio.open_unix_connection(addr)
    try:
        writer.write(raw_http)
        await writer.drain()
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
        head_lines = raw_head[:-4].decode("latin-1").split("\r\n")
        status = int(head_lines[0].split(" ")[1])
        hdrs: dict[str, str] = {}
        for row in head_lines[1:]:
            k, sep, v = row.partition(":")
            if sep:
                hdrs[k.strip().lower()] = v.strip()
        length = int(hdrs.get("content-length") or "0")
        body = await asyncio.wait_for(reader.readexactly(length), 5.0) if length else b""
        return status, hdrs, body
    finally:
        writer.close()


class AuthStoreTest(unittest.TestCase):
    def test_0600_atomic_json_no_plaintext_token_and_no_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            store = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            device, raw_token = store.create_device(label="Laptop", ua_summary="Chrome", now=1000.0)

            self.assertTrue(store.store_path.is_file())
            self.assertEqual(store.store_path.parent.name, "hub")
            self.assertEqual(stat.S_IMODE(store.store_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(store.hub_dir.stat().st_mode), 0o700)
            self.assertEqual([p.name for p in store.hub_dir.iterdir()], ["auth-store.json"])

            raw_text = store.store_path.read_text(encoding="utf-8")
            self.assertNotIn(raw_token, raw_text)
            self.assertIn(auth_store.hash_token(raw_token), raw_text)

            reloaded = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            verified = reloaded.verify_session(raw_token, now=1010.0)
            self.assertIsNotNone(verified)
            assert verified is not None
            self.assertEqual(verified["device_id"], device["device_id"])

            pair_tok, pair_path = reloaded.issue_pair_token(ttl=3600, now=1000.0)
            self.assertEqual(stat.S_IMODE(pair_path.stat().st_mode), 0o600)
            self.assertNotIn(pair_tok, pair_path.read_text(encoding="utf-8"))
            self.assertTrue(reloaded.consume_pair_token(pair_tok, now=1020.0))
            self.assertFalse(reloaded.consume_pair_token(pair_tok, now=1021.0))

    def test_timestamp_5min_throttle_and_edquot_memory_degradation(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            store = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            device, raw_token = store.create_device(label="Phone", now=1000.0)
            sub = store.upsert_push_subscription(
                device["device_id"], "https://push.example.com/sub/1", "p256dh_val", "auth_val", now=1000.0
            )

            # Within 5-minute throttle window: memory updates, disk unchanged.
            verified = store.verify_session(raw_token, now=1100.0)
            assert verified is not None
            self.assertEqual(verified["last_used_at"], 1100.0)
            store.mark_push_ok(sub["sub_id"], now=1120.0)
            disk_mid = json.loads(store.store_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_mid["devices"][device["device_id"]]["last_used_at"], 1000.0)
            self.assertIsNone(disk_mid["push_subscriptions"][sub["sub_id"]]["last_ok_at"])

            # Past 5-minute window under EDQUOT: degrades gracefully to memory-only without breaking login or file.
            def raise_edquot(_path, _data):
                raise OSError(errno.EDQUOT, "Disk quota exceeded")

            with mock.patch.object(auth_store, "atomic_write_private_bytes", side_effect=raise_edquot):
                verified_edquot = store.verify_session(raw_token, now=1400.0)
            assert verified_edquot is not None
            self.assertEqual(verified_edquot["last_used_at"], 1400.0)
            self.assertIn("OSError", store.last_flush_error)
            disk_intact = json.loads(store.store_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_intact["schema_version"], 1)

            # After quota clears, flush succeeds.
            self.assertTrue(store.flush_if_dirty(now=1401.0))
            disk_after = json.loads(store.store_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_after["devices"][device["device_id"]]["last_used_at"], 1400.0)
            self.assertEqual(disk_after["push_subscriptions"][sub["sub_id"]]["last_ok_at"], 1120.0)

    def test_write_before_commit_edquot_backoff_and_reload_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            store = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            dev, raw_tok = store.create_device(label="Primary", now=1000.0)

            # Structural write failure under EDQUOT does not leave phantom device in memory.
            with mock.patch.object(
                auth_store, "atomic_write_private_bytes", side_effect=OSError(errno.EDQUOT, "Quota exceeded")
            ):
                with self.assertRaises(OSError):
                    store.create_device(label="Phantom", now=1010.0)
            self.assertEqual(len(store.list_devices()), 1)

            # Throttled failure under EROFS/EDQUOT backs off for the full 300s window (no per-request write storm).
            write_calls = 0

            def fail_erofs(_path, _data):
                nonlocal write_calls
                write_calls += 1
                raise OSError(errno.EROFS, "Read-only file system")

            with mock.patch.object(auth_store, "atomic_write_private_bytes", side_effect=fail_erofs):
                self.assertIsNotNone(store.verify_session(raw_tok, now=1400.0))
                self.assertIsNotNone(store.verify_session(raw_tok, now=1401.0))
                self.assertIsNotNone(store.verify_session(raw_tok, now=1500.0))
            self.assertEqual(write_calls, 1)

            # Unreadable existing auth-store.json on reload refuses destructive overwrite.
            store2 = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            with mock.patch.object(Path, "read_text", side_effect=OSError(errno.EIO, "NFS stale")):
                store2.reload()
                with self.assertRaises(OSError):
                    store2.create_device(label="ShouldFail", now=1600.0)
            # Disk file remains intact with the original device.
            reloaded = auth_store.AuthStore(data_home, throttle_seconds=300.0)
            self.assertEqual([d["device_id"] for d in reloaded.list_devices()], [dev["device_id"]])

            # Revoke under EDQUOT still revokes in memory and invalidates the token immediately.
            with mock.patch.object(
                auth_store, "atomic_write_private_bytes", side_effect=OSError(errno.EDQUOT, "Quota exceeded")
            ):
                self.assertTrue(reloaded.revoke_device(dev["device_id"], now=1700.0))
            self.assertIsNone(reloaded.verify_session(raw_tok, now=1701.0))


class AuthServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_home = Path(self._tmp.name) / "data"
        self.cfg = hub_config.HubConfig(host="127.0.0.1", port=18660)
        self.store = auth_store.AuthStore(self.data_home)
        self.passkeys = passkey.PasskeyManager()
        self.vapid = webpush.VapidKeys(self.data_home)
        self.svc = auth.AuthService(self.store, self.cfg, self.passkeys, self.vapid)
        self.origin = "http://127.0.0.1:18660"

    def tearDown(self):
        self._tmp.cleanup()

    def test_cookie_isolation_csrf_origin_and_capabilities(self):
        cap_resp = self.svc.handle_http(_make_request("GET", "/api/v1/auth/capabilities"))
        assert cap_resp is not None
        self.assertEqual(cap_resp.status, 200)
        caps = json.loads(cap_resp.body.decode("utf-8"))
        self.assertEqual(caps["cryptography"]["available"], HAS_CRYPTO)
        self.assertEqual(caps["passkey"]["algorithms"], ["ES256", "RS256"])
        self.assertEqual(caps["passkey"]["attestation"], "none")

        r_no_origin = self.svc.handle_http(
            _make_request("POST", "/api/v1/auth/password", body={"password": "x"}, headers={"X-Covey-CSRF": "1"})
        )
        assert r_no_origin is not None
        self.assertEqual(r_no_origin.status, 403)
        self.assertEqual(json.loads(r_no_origin.body)["code"], "origin_invalid")

        r_bad_origin = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/password",
                body={"password": "x"},
                headers={"Origin": "https://evil.example.com", "X-Covey-CSRF": "1"},
            )
        )
        assert r_bad_origin is not None
        self.assertEqual(r_bad_origin.status, 403)
        self.assertEqual(json.loads(r_bad_origin.body)["code"], "origin_invalid")

        r_no_csrf = self.svc.handle_http(
            _make_request("POST", "/api/v1/auth/password", body={"password": "x"}, headers={"Origin": self.origin})
        )
        assert r_no_csrf is not None
        self.assertEqual(r_no_csrf.status, 403)
        self.assertEqual(json.loads(r_no_csrf.body)["code"], "csrf_invalid")

        # Legacy covey_session cookie alone is never accepted.
        r_legacy = self.svc.handle_http(
            _make_request("GET", "/api/v1/auth/me", headers={"Cookie": "covey_session=legacy_value"})
        )
        assert r_legacy is not None
        self.assertEqual(r_legacy.status, 401)

        # Capabilities explicitly reports unavailable when cryptography is missing, and tunnel fails closed (403).
        with mock.patch.object(
            passkey,
            "cryptography_status",
            return_value={"available": False, "version": "", "error": "No module named 'cryptography'"},
        ):
            cap_missing = self.svc.handle_http(_make_request("GET", "/api/v1/auth/capabilities"))
            assert cap_missing is not None
            body_missing = json.loads(cap_missing.body.decode("utf-8"))
            self.assertFalse(body_missing["cryptography"]["available"])
            self.assertFalse(body_missing["passkey"]["available"])
            self.assertFalse(body_missing["webpush"]["available"])

        unconfigured_tunnel = self.svc.check_tunnel(_make_request("GET", "/healthz", via_tunnel=True))
        assert unconfigured_tunnel is not None
        self.assertEqual(unconfigured_tunnel.status, 403)

    def test_pair_approval_scrypt_password_and_instant_ws_revocation(self):
        revoked_ids: list[str] = []
        self.svc.add_revocation_listener(revoked_ids.append)

        pair_tok, _ = self.store.issue_pair_token()
        r_pair = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/pair",
                body={"token": pair_tok, "label": "Primary"},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_pair is not None
        self.assertEqual(r_pair.status, 200)
        set_cookie = dict(r_pair.headers)["Set-Cookie"]
        self.assertTrue(set_cookie.startswith("covey_hub_session="))
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        cookie_val = set_cookie.split(";", 1)[0]

        r_set = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/password/set",
                body={"password": "correct-horse-battery"},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1", "Cookie": cookie_val},
            )
        )
        assert r_set is not None
        self.assertEqual(r_set.status, 200)

        r_pwd_bad = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/password",
                body={"password": "wrong-password"},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_pwd_bad is not None
        self.assertEqual(r_pwd_bad.status, 401)

        r_pwd_ok = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/password",
                body={"password": "correct-horse-battery", "label": "Second"},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_pwd_ok is not None
        self.assertEqual(r_pwd_ok.status, 200)
        second_dev = json.loads(r_pwd_ok.body)["device_id"]

        r_start = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/approval/start",
                body={"label": "Tablet"},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_start is not None
        started = json.loads(r_start.body)
        self.assertEqual(len(started["code"]), auth.APPROVAL_CODE_DIGITS)
        self.assertTrue(started["code"].isascii() and started["code"].isdigit())
        r_early = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/approval/finish",
                body={"request_id": started["request_id"]},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_early is not None
        self.assertEqual(r_early.status, 401)
        detail = self.svc.approve_login_detail(started["code"])
        self.assertIsNotNone(detail)
        assert detail is not None
        self.assertEqual(detail["label"], "Tablet")
        self.assertEqual(detail["peer_ip"], "127.0.0.1")
        # Already-approved entry cannot be approved a second time.
        self.assertFalse(self.svc.approve_login(started["code"]))
        r_done = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/approval/finish",
                body={"request_id": started["request_id"]},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_done is not None
        self.assertEqual(r_done.status, 200)

        r_rev = self.svc.handle_http(
            _make_request(
                "POST",
                f"/api/v1/auth/devices/{second_dev}/revoke",
                headers={"Origin": self.origin, "X-Covey-CSRF": "1", "Cookie": cookie_val},
            )
        )
        assert r_rev is not None
        self.assertEqual(r_rev.status, 200)
        self.assertEqual(revoked_ids, [second_dev])

    def test_rate_limit_by_ip_approval_queue_cap_pair_get_readonly_and_passkey_delete_guard(self):
        # Fresh ephemeral source ports from the same IP share one rate-limit bucket and hit 429.
        self.store.set_password_hash(auth.hash_password("CorrectHorseBatteryStaple"))
        statuses = []
        for idx in range(15):
            req = http_proto.HttpRequest(
                method="POST",
                target="/api/v1/auth/password",
                path="/api/v1/auth/password",
                query=(),
                version="HTTP/1.1",
                headers=(("origin", self.origin), ("x-covey-csrf", "1")),
                body=json.dumps({"password": f"wrong-{idx}"}).encode("utf-8"),
                peer=f"127.0.0.1:{40000 + idx}",
            )
            resp = self.svc.handle_http(req)
            assert resp is not None
            statuses.append(resp.status)
        self.assertIn(429, statuses)
        self.assertEqual(statuses[:12], [401] * 12)

        # Password over 1024 bytes is rejected.
        with self.assertRaises(ValueError):
            auth.hash_password("a" * (auth.PASSWORD_MAX_BYTES + 1))

        # Pending approval queue caps at APPROVAL_MAX_PENDING and enforces unique codes.
        codes = set()
        for idx in range(auth.APPROVAL_MAX_PENDING):
            entry = self.svc.start_approval(label=f"Dev{idx}", peer=f"198.51.100.{idx + 1}:5000")
            codes.add(entry["code"])
        self.assertEqual(len(codes), auth.APPROVAL_MAX_PENDING)
        with self.assertRaises(http_proto.HttpError) as cap_ctx:
            self.svc.start_approval(label="Overflow", peer="198.51.100.99:5000")
        self.assertEqual(cap_ctx.exception.status, 429)

        # Duplicate Origin and malformed Origin port return 403 cleanly without unhandled ValueError.
        dup_orig = http_proto.HttpRequest(
            method="POST",
            target="/api/v1/auth/password",
            path="/api/v1/auth/password",
            query=(),
            version="HTTP/1.1",
            headers=(("origin", self.origin), ("origin", "https://evil.example"), ("x-covey-csrf", "1")),
            body=b"{}",
            peer="198.51.100.50:1234",
        )
        r_dup = self.svc.handle_http(dup_orig)
        assert r_dup is not None and r_dup.status == 403
        bad_port = _make_request(
            "POST",
            "/api/v1/auth/password",
            body={},
            headers={"Origin": f"{self.origin}.evil.com", "X-Covey-CSRF": "1"},
        )
        r_bad_port = self.svc.handle_http(bad_port)
        assert r_bad_port is not None and r_bad_port.status == 403

        # GET /pair?token=... renders a read-only no-store confirmation page without consuming the token.
        pair_tok, _ = self.store.issue_pair_token()
        get_pair = http_proto.HttpRequest(
            method="GET",
            target=f"/pair?token={pair_tok}",
            path="/pair",
            query=(("token", pair_tok),),
            version="HTTP/1.1",
            headers=(),
            peer="198.51.100.20:1234",
        )
        r_get_pair = self.svc.handle_http(get_pair)
        assert r_get_pair is not None
        self.assertEqual(r_get_pair.status, 200)
        hdrs_pair = dict(r_get_pair.headers)
        self.assertEqual(hdrs_pair["Cache-Control"], "no-store")
        self.assertEqual(hdrs_pair["Referrer-Policy"], "no-referrer")
        self.assertNotIn("Set-Cookie", hdrs_pair)
        # Token is still valid for POST /api/v1/auth/pair consumption.
        r_post_pair = self.svc.handle_http(
            _make_request(
                "POST",
                "/api/v1/auth/pair",
                body={"token": pair_tok},
                headers={"Origin": self.origin, "X-Covey-CSRF": "1"},
            )
        )
        assert r_post_pair is not None and r_post_pair.status == 200
        cookie_val = dict(r_post_pair.headers)["Set-Cookie"].split(";", 1)[0]

        # DELETE /api/v1/auth/passkey/owner_password must return 404 and NEVER delete the owner password.
        r_del_pwd = self.svc.handle_http(
            _make_request(
                "DELETE",
                "/api/v1/auth/passkey/owner_password",
                headers={"Origin": self.origin, "X-Covey-CSRF": "1", "Cookie": cookie_val},
            )
        )
        assert r_del_pwd is not None
        self.assertEqual(r_del_pwd.status, 404)
        self.assertTrue(self.store.get_password_hash())

        # /api/v1/authx does not fall into auth routes; /capabilities does not create vapid.pem on disk.
        self.assertIsNone(self.svc.handle_http(_make_request("GET", "/api/v1/authx")))
        self.assertFalse(self.vapid.pem_path.exists())
        self.svc.handle_http(_make_request("GET", "/api/v1/auth/capabilities"))
        self.assertFalse(self.vapid.pem_path.exists())

        # Revoke under EDQUOT still triggers revocation listeners and returns 200 JSON.
        kicked: list[str] = []
        self.svc.add_revocation_listener(kicked.append)
        victim, _ = self.store.create_device(label="Victim")
        with mock.patch.object(
            auth_store, "atomic_write_private_bytes", side_effect=OSError(errno.EDQUOT, "Quota exceeded")
        ):
            r_edq = self.svc.handle_http(
                _make_request(
                    "POST",
                    f"/api/v1/auth/devices/{victim['device_id']}/revoke",
                    headers={"Origin": self.origin, "X-Covey-CSRF": "1", "Cookie": cookie_val},
                )
            )
        assert r_edq is not None and r_edq.status == 200
        self.assertEqual(kicked, [victim["device_id"]])


@unittest.skipUnless(HAS_CRYPTO, "cryptography is required for Ed25519 tunnel and Web Push tests")
class TunnelEd25519AndWebPushTest(unittest.TestCase):
    def test_ed25519_tunnel_socket_end_to_end_and_replay_rejection(self):
        priv1 = ed25519.Ed25519PrivateKey.generate()
        priv2 = ed25519.Ed25519PrivateKey.generate()
        pub1 = priv1.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        pub2_pem = priv2.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        verifier = auth.TunnelVerifier(
            owner_uid="owner-42",
            public_keys={"k1": pub1, "k2": pub2_pem},
            machine_id="devbox-1",
            jti_ttl=120.0,
        )

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_home = base / "data"
                ctrl_sock = base / "ctrl.sock"
                tunnel_sock = base / "tunnel.sock"
                srv = hub_server.HubServer(
                    data_home=data_home,
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=ctrl_sock,
                    tunnel_sock_path=tunnel_sock,
                    tunnel_verifier=verifier,
                )
                await srv.start()
                try:
                    self.assertEqual(stat.S_IMODE(ctrl_sock.stat().st_mode), 0o600)
                    self.assertEqual(stat.S_IMODE(tunnel_sock.stat().st_mode), 0o600)

                    # Missing header on tunnel.sock -> 403.
                    st_missing, _, _ = await _unix_http_request(
                        tunnel_sock,
                        b"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\nConnection: close\r\n\r\n",
                    )
                    self.assertEqual(st_missing, 403)

                    import time as _time

                    now = _time.time()
                    # Valid k1 assertion -> 200.
                    tok1 = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": now + 60, "jti": "jti-1"}
                    )
                    req1 = (
                        f"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\n"
                        f"X-Covey-Verified-Owner: {tok1}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                    st_ok, _, body_ok = await _unix_http_request(tunnel_sock, req1)
                    self.assertEqual(st_ok, 200)
                    self.assertTrue(json.loads(body_ok)["ok"])

                    # Replaying exact same jti within 120s -> 403!
                    st_replay, _, _ = await _unix_http_request(tunnel_sock, req1)
                    self.assertEqual(st_replay, 403)

                    # Rotated k2 key -> 200!
                    tok2 = _make_ed25519_assertion(
                        priv2, "k2", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": now + 60, "jti": "jti-2"}
                    )
                    req2 = (
                        f"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\n"
                        f"X-Covey-Verified-Owner: {tok2}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                    st_k2, _, _ = await _unix_http_request(tunnel_sock, req2)
                    self.assertEqual(st_k2, 200)

                    # Wrong owner_uid -> 403!
                    tok_wrong = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "intruder", "machine_id": "devbox-1", "exp": now + 60, "jti": "jti-3"}
                    )
                    req_wrong = (
                        f"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\n"
                        f"X-Covey-Verified-Owner: {tok_wrong}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                    st_wrong, _, _ = await _unix_http_request(tunnel_sock, req_wrong)
                    self.assertEqual(st_wrong, 403)

                    # Expired assertion -> 403!
                    tok_exp = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": now - 5, "jti": "jti-4"}
                    )
                    req_exp = (
                        f"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\n"
                        f"X-Covey-Verified-Owner: {tok_exp}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                    st_exp, _, _ = await _unix_http_request(tunnel_sock, req_exp)
                    self.assertEqual(st_exp, 403)

                    # Missing or wrong typ / aud -> 403!
                    for bad_claims in (
                        {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": now + 60, "jti": "jti-no-typ"},
                        {
                            "typ": "covey-tunnel-jwt",
                            "aud": "covey-tunnel-register",
                            "owner_uid": "owner-42",
                            "machine_id": "devbox-1",
                            "exp": now + 60,
                            "jti": "jti-wrong-typ",
                        },
                        {
                            "typ": auth.TUNNEL_ASSERTION_TYP,
                            "aud": "wrong-aud",
                            "owner_uid": "owner-42",
                            "machine_id": "devbox-1",
                            "exp": now + 60,
                            "jti": "jti-wrong-aud",
                        },
                    ):
                        tok_bad = _make_raw_ed25519_assertion(
                            priv1, "k1", json.dumps(bad_claims, separators=(",", ":")).encode("utf-8")
                        )
                        req_bad = (
                            f"GET /healthz HTTP/1.1\r\nHost: hub.example.com\r\n"
                            f"X-Covey-Verified-Owner: {tok_bad}\r\nConnection: close\r\n\r\n"
                        ).encode("ascii")
                        st_bad, _, _ = await _unix_http_request(tunnel_sock, req_bad)
                        self.assertEqual(st_bad, 403)

                    # exp: NaN and exp too far ahead (> 120s) -> rejected!
                    tok_nan = _make_raw_ed25519_assertion(
                        priv1,
                        "k1",
                        b'{"typ":"covey-owner-assert","aud":"covey-hub-owner","owner_uid":"owner-42","machine_id":"devbox-1","exp":NaN,"jti":"jti-nan"}',
                    )
                    with self.assertRaises(auth.TunnelAuthError):
                        verifier.verify(tok_nan, now=now)

                    tok_far = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": now + 200, "jti": "jti-far"}
                    )
                    with self.assertRaises(auth.TunnelAuthError):
                        verifier.verify(tok_far, now=now)

                    # Full jti cache fails closed without evicting unexpired entries.
                    tiny = auth.TunnelVerifier(
                        owner_uid="owner-42",
                        public_keys={"k1": pub1},
                        machine_id="devbox-1",
                        max_jti_entries=2,
                    )
                    t0 = 1_700_000_000.0
                    t_a = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": t0 + 100, "jti": "a"}
                    )
                    t_b = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": t0 + 100, "jti": "b"}
                    )
                    t_c = _make_ed25519_assertion(
                        priv1, "k1", {"owner_uid": "owner-42", "machine_id": "devbox-1", "exp": t0 + 100, "jti": "c"}
                    )
                    tiny.verify(t_a, now=t0)
                    tiny.verify(t_b, now=t0)
                    with self.assertRaises(auth.TunnelAuthError):
                        tiny.verify(t_c, now=t0 + 10)
                    # Unexpired 'a' is still remembered and rejected on replay.
                    with self.assertRaises(auth.TunnelAuthError):
                        tiny.verify(t_a, now=t0 + 50)
                finally:
                    await srv.stop(drain_timeout=0.3)

        asyncio.run(scenario())

    def test_webpush_ssrf_https_only_dns_rebinding_and_plaintext_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            vapid = webpush.VapidKeys(data_home)
            # Plaintext http://, non-443 ports, userinfo and private/loopback/metadata IPs are rejected.
            private_v4 = ".".join(("10", "0", "0", "1"))
            for bad_ep in (
                "http://push.example.com/v1/abc",
                "https://push.example.com:8443/v1/abc",
                "https://user:pass@localhost/v1/abc",
                "https://127.0.0.1/healthz",
                "https://169.254.169.254/latest/meta-data/",
                "https://[::1]/internal",
                f"https://{private_v4}/admin",
                "https://localhost/push",
            ):
                with self.assertRaises(webpush.WebPushError, msg=bad_ep):
                    webpush.validate_push_endpoint(bad_ep)
                with self.assertRaises(webpush.WebPushError, msg=bad_ep):
                    vapid.auth_headers(bad_ep)

            # DNS returning any non-global IP alongside a public IP (rebinding) is rejected.
            mixed_dns = [
                (2, 1, 6, "", ("93.184.216.34", 443)),
                (2, 1, 6, "", ("127.0.0.1", 443)),
            ]
            with mock.patch("socket.getaddrinfo", return_value=mixed_dns):
                with self.assertRaises(webpush.WebPushError):
                    webpush.resolve_global_ips("rebind.example.com", 443)

            # Plaintext exceeding MAX_PLAINTEXT_BYTES and invalid P-256 keys raise WebPushError.
            ua_priv = ec.generate_private_key(ec.SECP256R1())
            ua_pub = ua_priv.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
            p256dh_b64 = base64.urlsafe_b64encode(ua_pub).rstrip(b"=").decode("ascii")
            auth_b64 = base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode("ascii")
            with self.assertRaises(webpush.WebPushError):
                webpush.encrypt_aes128gcm(b"A" * (webpush.MAX_PLAINTEXT_BYTES + 1), p256dh_b64, auth_b64)
            bad_point = base64.urlsafe_b64encode(b"\x04" + b"\x00" * 64).rstrip(b"=").decode("ascii")
            with self.assertRaises(webpush.WebPushError):
                webpush.encrypt_aes128gcm(b"hi", bad_point, auth_b64)
            # Non-ASCII Retry-After digits never crash.
            self.assertIsNone(webpush.parse_retry_after("\xb2"))

    def test_vapid_0600_rfc8291_aes128gcm_and_429_retry_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            store = auth_store.AuthStore(data_home)
            vapid = webpush.VapidKeys(data_home)
            pub_b64 = vapid.public_key_b64
            self.assertTrue(pub_b64)
            self.assertEqual(stat.S_IMODE(vapid.pem_path.stat().st_mode), 0o600)

            vapid2 = webpush.VapidKeys(data_home)
            self.assertEqual(vapid2.public_key_b64, pub_b64)

            hdrs = vapid.auth_headers("https://push.example.com/v1/abc", ttl=3600)
            self.assertTrue(hdrs["Authorization"].startswith("vapid t="))
            self.assertIn(f", k={pub_b64}", hdrs["Authorization"])

            # Verify RFC 8291 aes128gcm encryption roundtrip.
            ua_priv = ec.generate_private_key(ec.SECP256R1())
            ua_pub_bytes = ua_priv.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
            auth_secret = os.urandom(16)
            p256dh_b64 = base64.urlsafe_b64encode(ua_pub_bytes).rstrip(b"=").decode("ascii")
            auth_b64 = base64.urlsafe_b64encode(auth_secret).rstrip(b"=").decode("ascii")

            plaintext = b'{"title":"Covey","body":"Hello push"}'
            wire_body = webpush.encrypt_aes128gcm(plaintext, p256dh_b64, auth_b64)
            salt = wire_body[:16]
            idlen = wire_body[20]
            self.assertEqual(idlen, 65)
            as_pub_bytes = wire_body[21 : 21 + idlen]
            ciphertext = wire_body[21 + idlen :]
            as_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
            shared = ua_priv.exchange(ec.ECDH(), as_pub)
            ikm = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=auth_secret,
                info=b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes,
            ).derive(shared)
            cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
            nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
            decrypted = AESGCM(cek).decrypt(nonce, ciphertext, b"")
            self.assertEqual(decrypted, plaintext + b"\x02")

            dev, _ = store.create_device(label="PushDev")
            sub = store.upsert_push_subscription(
                dev["device_id"], "https://push.example.com/v1/abc", p256dh_b64, auth_b64
            )
            sender = webpush.WebPushSender(vapid, store, max_retries=2, base_backoff=0.01)
            sleeps: list[float] = []
            responses = iter([(429, {"retry-after": "2"}), (201, {})])

            async def fake_post(_ep, _body, _headers):
                return next(responses)

            async def fake_sleep(delay):
                sleeps.append(delay)

            with mock.patch.object(sender, "_post_once", side_effect=fake_post), mock.patch.object(
                asyncio, "sleep", side_effect=fake_sleep
            ):
                result = asyncio.run(sender.send(sub, {"title": "ping"}))
            self.assertTrue(result.ok)
            self.assertEqual(result.status, 201)
            self.assertEqual(result.attempts, 2)
            self.assertEqual(sleeps, [2.0])

            with mock.patch.object(sender, "_post_once", return_value=(410, {})):
                gone_res = asyncio.run(sender.send(sub, {"title": "ping"}))
            self.assertFalse(gone_res.ok)
            self.assertTrue(gone_res.gone)
            self.assertEqual(store.list_push_subscriptions(), [])


if __name__ == "__main__":
    unittest.main()
