"""Unit tests for WebAuthn Passkey pure-stdlib CBOR, ES256/RS256 verification and signCount 0==0 rules."""
from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path

from covey.hub import auth, auth_store, config as hub_config, http_proto, passkey, webpush

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


def _cbor_head(major: int, value: int) -> bytes:
    prefix = major << 5
    if value < 24:
        return bytes([prefix | value])
    if value < 256:
        return bytes([prefix | 24, value])
    if value < 65536:
        return bytes([prefix | 25]) + value.to_bytes(2, "big")
    return bytes([prefix | 26]) + value.to_bytes(4, "big")


def _cbor_encode(obj: object) -> bytes:
    if isinstance(obj, bool):
        return bytes([0xF5 if obj else 0xF4])
    if obj is None:
        return bytes([0xF6])
    if isinstance(obj, int):
        if obj >= 0:
            return _cbor_head(0, obj)
        return _cbor_head(1, -1 - obj)
    if isinstance(obj, bytes):
        return _cbor_head(2, len(obj)) + obj
    if isinstance(obj, str):
        raw = obj.encode("utf-8")
        return _cbor_head(3, len(raw)) + raw
    if isinstance(obj, list):
        return _cbor_head(4, len(obj)) + b"".join(_cbor_encode(item) for item in obj)
    if isinstance(obj, dict):
        return _cbor_head(5, len(obj)) + b"".join(_cbor_encode(k) + _cbor_encode(v) for k, v in obj.items())
    raise TypeError(f"unsupported test CBOR type: {type(obj)}")


def _make_attestation(rp_id: str, cred_id: bytes, cose_bytes: bytes, sign_count: int = 0) -> bytes:
    rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    flags = passkey.FLAG_UP | passkey.FLAG_UV | passkey.FLAG_AT
    aaguid = b"\x00" * 16
    auth_data = rp_hash + bytes([flags]) + struct.pack(">I", sign_count) + aaguid + struct.pack(">H", len(cred_id))
    auth_data += cred_id + cose_bytes
    return _cbor_encode({"fmt": "none", "attStmt": {}, "authData": auth_data})


def _make_assertion_auth_data(rp_id: str, sign_count: int, flags: int = passkey.FLAG_UP | passkey.FLAG_UV) -> bytes:
    rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    return rp_hash + bytes([flags]) + struct.pack(">I", sign_count)


class CborDecoderTest(unittest.TestCase):
    def test_definite_and_indefinite_cbor_types(self):
        sample = {1: 2, 3: -7, -1: 1, "fmt": "none", "bytes": b"\x01\x02", "list": [True, False, None, 300]}
        self.assertEqual(passkey.cbor_decode(_cbor_encode(sample)), sample)

        # Indefinite-length map, array, byte string and text string.
        indef = (
            b"\xbf"  # indef map
            b"\x7f\x61a\x61b\xff"  # indef text "ab"
            b"\x5f\x41\x01\x42\x02\x03\xff"  # indef bytes b"\x01\x02\x03"
            b"\x61x"  # key "x"
            b"\x9f\x01\x20\xff"  # indef array [1, -1]
            b"\xff"
        )
        self.assertEqual(passkey.cbor_decode(indef), {"ab": b"\x01\x02\x03", "x": [1, -1]})

        # Trailing garbage, duplicate keys, unhashable keys, nested indefinite strings and oversize CBOR are rejected.
        with self.assertRaises(ValueError):
            passkey.cbor_decode(_cbor_encode(1) + b"\x00")
        with self.assertRaises(ValueError):
            passkey.cbor_decode(b"\xa2\x01\x01\x01\x02")
        with self.assertRaises(ValueError):
            passkey.cbor_decode(b"\xa1\x80\x00")
        with self.assertRaises(ValueError):
            passkey.cbor_decode(b"\x5f\x5f\x41\x61\xff\xff")
        with self.assertRaises(ValueError):
            passkey.cbor_decode(b"\x00" * (passkey.CBOR_MAX_BYTES + 1))

        # Non-ASCII base64url raises PasskeyError instead of UnicodeEncodeError.
        with self.assertRaises(passkey.PasskeyError):
            passkey.b64url_decode("\u2603")


@unittest.skipUnless(HAS_CRYPTO, "cryptography is required for Passkey ES256/RS256 tests")
class PasskeyFlowTest(unittest.TestCase):
    def test_es256_zero_padded_coords_and_sign_count_0_equals_0(self):
        mgr = passkey.PasskeyManager()
        rp_id = "127.0.0.1"
        origin = "http://127.0.0.1:18660"

        # Generate P-256 key and strip any leading zero from x/y to exercise 32-byte zero padding.
        priv = ec.generate_private_key(ec.SECP256R1())
        nums = priv.public_key().public_numbers()
        x_bytes = nums.x.to_bytes(32, "big").lstrip(b"\x00") or b"\x00"
        y_bytes = nums.y.to_bytes(32, "big").lstrip(b"\x00") or b"\x00"
        cose_es256 = _cbor_encode({1: 2, 3: passkey.ALG_ES256, -1: 1, -2: x_bytes, -3: y_bytes})

        opts = mgr.begin_registration(rp_id)
        self.assertEqual(opts["attestation"], "none")
        self.assertEqual(opts["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual([p["alg"] for p in opts["pubKeyCredParams"]], [-7, -257])

        client_data = json.dumps(
            {"type": "webauthn.create", "challenge": opts["challenge"], "origin": origin}
        ).encode("utf-8")
        att = _make_attestation(rp_id, b"es256-cred-1", cose_es256, sign_count=0)
        registered = mgr.finish_registration(
            challenge=opts["challenge"],
            client_data_b64=passkey.b64url_encode(client_data),
            attestation_object_b64=passkey.b64url_encode(att),
            allowed_origins=[origin],
            transports=["internal"],
        )
        self.assertEqual(registered["alg"], passkey.ALG_ES256)
        self.assertEqual(registered["sign_count"], 0)

        # Single-use challenge cannot be replayed.
        with self.assertRaises(passkey.PasskeyError):
            mgr.finish_registration(
                challenge=opts["challenge"],
                client_data_b64=passkey.b64url_encode(client_data),
                attestation_object_b64=passkey.b64url_encode(att),
                allowed_origins=[origin],
            )

        # Authenticate with signCount == 0 while stored signCount == 0 (synced passkey: MUST succeed!).
        auth_opts = mgr.begin_authentication(rp_id, allow_credential_ids=[registered["credential_id"]])
        auth_cd = json.dumps(
            {"type": "webauthn.get", "challenge": auth_opts["challenge"], "origin": origin}
        ).encode("utf-8")
        auth_data_0 = _make_assertion_auth_data(rp_id, sign_count=0)
        sig_0 = priv.sign(auth_data_0 + hashlib.sha256(auth_cd).digest(), ec.ECDSA(hashes.SHA256()))
        new_count = mgr.finish_authentication(
            challenge=auth_opts["challenge"],
            credential_record=registered,
            client_data_b64=passkey.b64url_encode(auth_cd),
            authenticator_data_b64=passkey.b64url_encode(auth_data_0),
            signature_b64=passkey.b64url_encode(sig_0),
            allowed_origins=[origin],
        )
        self.assertEqual(new_count, 0)

        # Once signCount advances to 5, replaying signCount 5 or rolling back to 0 MUST be rejected.
        registered_5 = {**registered, "sign_count": 5}
        for bad_count in (5, 3, 0):
            o = mgr.begin_authentication(rp_id)
            cd = json.dumps({"type": "webauthn.get", "challenge": o["challenge"], "origin": origin}).encode("utf-8")
            ad = _make_assertion_auth_data(rp_id, sign_count=bad_count)
            sig = priv.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
            with self.assertRaises(passkey.PasskeyError) as ctx:
                mgr.finish_authentication(
                    challenge=o["challenge"],
                    credential_record=registered_5,
                    client_data_b64=passkey.b64url_encode(cd),
                    authenticator_data_b64=passkey.b64url_encode(ad),
                    signature_b64=passkey.b64url_encode(sig),
                    allowed_origins=[origin],
                )
            self.assertEqual(ctx.exception.code, "forbidden")

        # Advancing from 5 -> 6 succeeds.
        o_ok = mgr.begin_authentication(rp_id)
        cd_ok = json.dumps({"type": "webauthn.get", "challenge": o_ok["challenge"], "origin": origin}).encode("utf-8")
        ad_ok = _make_assertion_auth_data(rp_id, sign_count=6)
        sig_ok = priv.sign(ad_ok + hashlib.sha256(cd_ok).digest(), ec.ECDSA(hashes.SHA256()))
        self.assertEqual(
            mgr.finish_authentication(
                challenge=o_ok["challenge"],
                credential_record=registered_5,
                client_data_b64=passkey.b64url_encode(cd_ok),
                authenticator_data_b64=passkey.b64url_encode(ad_ok),
                signature_b64=passkey.b64url_encode(sig_ok),
                allowed_origins=[origin],
            ),
            6,
        )

    def test_rs256_registration_authentication_and_lost_device_recovery(self):
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        nums = priv.public_key().public_numbers()
        n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
        e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
        cose_rs256 = _cbor_encode({1: 3, 3: passkey.ALG_RS256, -1: n_bytes, -2: e_bytes})

        with tempfile.TemporaryDirectory() as tmp:
            data_home = Path(tmp) / "data"
            cfg = hub_config.HubConfig(host="127.0.0.1", port=18660)
            store = auth_store.AuthStore(data_home)
            svc = auth.AuthService(store, cfg, passkey.PasskeyManager(), webpush.VapidKeys(data_home))
            origin = "http://127.0.0.1:18660"

            # Bootstrap session via one-time /pair token.
            pair_tok, _ = store.issue_pair_token()
            r_pair = svc.handle_http(
                http_proto.HttpRequest(
                    method="POST",
                    target="/api/v1/auth/pair",
                    path="/api/v1/auth/pair",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1")),
                    body=json.dumps({"token": pair_tok}).encode("utf-8"),
                )
            )
            assert r_pair is not None and r_pair.status == 200
            cookie = dict(r_pair.headers)["Set-Cookie"].split(";", 1)[0]

            # Register RS256 passkey over HTTP API.
            r_opts = svc.handle_http(
                http_proto.HttpRequest(
                    method="POST",
                    target="/api/v1/auth/passkey/register/options",
                    path="/api/v1/auth/passkey/register/options",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1"), ("cookie", cookie)),
                )
            )
            assert r_opts is not None and r_opts.status == 200
            opts = json.loads(r_opts.body)
            cd_reg = json.dumps({"type": "webauthn.create", "challenge": opts["challenge"], "origin": origin}).encode("utf-8")
            att = _make_attestation("127.0.0.1", b"rs256-cred-1", cose_rs256, sign_count=0)
            r_reg = svc.handle_http(
                http_proto.HttpRequest(
                    method="POST",
                    target="/api/v1/auth/passkey/register/verify",
                    path="/api/v1/auth/passkey/register/verify",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1"), ("cookie", cookie)),
                    body=json.dumps({
                        "challenge": opts["challenge"],
                        "clientDataJSON": passkey.b64url_encode(cd_reg),
                        "attestationObject": passkey.b64url_encode(att),
                        "label": "YubiKey RS256",
                    }).encode("utf-8"),
                )
            )
            assert r_reg is not None and r_reg.status == 200
            reg_body = json.loads(r_reg.body)

            # Login with RS256 passkey.
            r_lopts = svc.handle_http(
                http_proto.HttpRequest(
                    method="POST",
                    target="/api/v1/auth/passkey/login/options",
                    path="/api/v1/auth/passkey/login/options",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1")),
                )
            )
            assert r_lopts is not None and r_lopts.status == 200
            lopts = json.loads(r_lopts.body)
            cd_auth = json.dumps({"type": "webauthn.get", "challenge": lopts["challenge"], "origin": origin}).encode("utf-8")
            ad_auth = _make_assertion_auth_data("127.0.0.1", sign_count=1)
            sig = priv.sign(ad_auth + hashlib.sha256(cd_auth).digest(), padding.PKCS1v15(), hashes.SHA256())
            r_login = svc.handle_http(
                http_proto.HttpRequest(
                    method="POST",
                    target="/api/v1/auth/passkey/login/verify",
                    path="/api/v1/auth/passkey/login/verify",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1")),
                    body=json.dumps({
                        "challenge": lopts["challenge"],
                        "credentialId": reg_body["credential_id"],
                        "clientDataJSON": passkey.b64url_encode(cd_auth),
                        "authenticatorData": passkey.b64url_encode(ad_auth),
                        "signature": passkey.b64url_encode(sig),
                    }).encode("utf-8"),
                )
            )
            assert r_login is not None and r_login.status == 200
            self.assertIn("covey_hub_session=", dict(r_login.headers)["Set-Cookie"])

            # Lost-device recovery: delete passkey credential when authenticated via /pair.
            r_del = svc.handle_http(
                http_proto.HttpRequest(
                    method="DELETE",
                    target=f"/api/v1/auth/passkey/{reg_body['cred_id']}",
                    path=f"/api/v1/auth/passkey/{reg_body['cred_id']}",
                    query=(),
                    version="HTTP/1.1",
                    headers=(("origin", origin), ("x-covey-csrf", "1"), ("cookie", cookie)),
                )
            )
            assert r_del is not None and r_del.status == 200
            self.assertEqual(store.list_passkeys(), [])

    def test_weak_rsa_zero_cred_id_bool_curve_cross_origin_and_challenge_cap(self):
        # 1024-bit RSA COSE key is rejected.
        weak_priv = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        nums = weak_priv.public_key().public_numbers()
        n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
        e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
        cose_weak = _cbor_encode({1: 3, 3: passkey.ALG_RS256, -1: n_bytes, -2: e_bytes})
        with self.assertRaises(passkey.PasskeyError):
            passkey.load_cose_public_key(cose_weak)

        # CBOR boolean True in curve (-1) is rejected for ES256.
        cose_bool_crv = _cbor_encode({1: 2, 3: passkey.ALG_ES256, -1: True, -2: b"\x01" * 32, -3: b"\x01" * 32})
        with self.assertRaises(passkey.PasskeyError):
            passkey.load_cose_public_key(cose_bool_crv)

        # Zero-length credential_id and trailing authData bytes without FLAG_ED are rejected.
        rp_hash = hashlib.sha256(b"localhost").digest()
        zero_cred = (
            rp_hash
            + bytes([passkey.FLAG_UP | passkey.FLAG_UV | passkey.FLAG_AT])
            + struct.pack(">I", 0)
            + (b"\x00" * 16)
            + struct.pack(">H", 0)
            + cose_weak
        )
        with self.assertRaises(passkey.PasskeyError):
            passkey.parse_auth_data(zero_cred, expect_attested=True)
        with self.assertRaises(passkey.PasskeyError):
            passkey.parse_auth_data(_make_assertion_auth_data("localhost", 1) + b"\x01", expect_attested=False)

        # crossOrigin: true is rejected and pending challenge cap returns rate_limited.
        mgr = passkey.PasskeyManager(max_challenges=2)
        o1 = mgr.begin_authentication("localhost")
        mgr.begin_authentication("localhost")
        with self.assertRaises(passkey.PasskeyError) as cap_ctx:
            mgr.begin_authentication("localhost")
        self.assertEqual(cap_ctx.exception.code, "rate_limited")
        bad_cd = json.dumps(
            {"type": "webauthn.get", "challenge": o1["challenge"], "origin": "http://localhost:18660", "crossOrigin": True}
        ).encode("utf-8")
        with self.assertRaises(passkey.PasskeyError) as cross_ctx:
            mgr.finish_authentication(
                challenge=o1["challenge"],
                credential_record={"public_key_cose_b64": "", "sign_count": 0},
                client_data_b64=passkey.b64url_encode(bad_cd),
                authenticator_data_b64=passkey.b64url_encode(_make_assertion_auth_data("localhost", 0)),
                signature_b64=passkey.b64url_encode(b"\x00"),
                allowed_origins=["http://localhost:18660"],
            )
        self.assertEqual(cross_ctx.exception.code, "origin_invalid")


if __name__ == "__main__":
    unittest.main()
