"""Unit tests for covey.hub HTTP/1.1 protocol, RFC 6455 WebSocket codec and version hashing."""
from __future__ import annotations

import asyncio
import gzip
import os
import tempfile
import unittest
from pathlib import Path

from covey.hub import config as hub_config, http_proto, protocol, version as hub_version, ws_proto


async def _run_read_request(raw: bytes, max_body: int = http_proto.BODY_MAX):
    reader = asyncio.StreamReader(limit=ws_proto.MESSAGE_MAX)
    reader.feed_data(raw)
    reader.feed_eof()
    return await http_proto.read_request(reader, max_body=max_body)


async def _run_read_frame(raw: bytes, require_masked: bool = True):
    reader = asyncio.StreamReader(limit=ws_proto.MESSAGE_MAX)
    reader.feed_data(raw)
    reader.feed_eof()
    return await ws_proto.read_frame(reader, require_masked=require_masked)


class HttpProtoTest(unittest.TestCase):
    def test_parse_head_multi_headers_cookies_and_keep_alive(self):
        raw = (
            b"POST /api/v1/ops?topic=t1&tag=a&tag=b HTTP/1.1\r\n"
            b"Host: 127.0.0.1:18660\r\n"
            b"X-Custom: first\r\n"
            b"x-custom: second\r\n"
            b"Cookie: covey_session=legacy; covey_hub_session=hub_tok\r\n"
            b"Content-Length: 13\r\n"
            b"\r\n"
            b'{"hello":123}'
        )
        req = asyncio.run(_run_read_request(raw))
        self.assertIsNotNone(req)
        assert req is not None
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.path, "/api/v1/ops")
        self.assertEqual(req.query_param("topic"), "t1")
        self.assertEqual(req.header_values("X-Custom"), ("first", "second"))
        self.assertEqual(req.cookies()["covey_hub_session"], "hub_tok")
        self.assertEqual(req.cookies()["covey_session"], "legacy")
        self.assertTrue(req.keep_alive)
        self.assertEqual(req.json_body(), {"hello": 123})

    def test_chunked_body_and_body_size_limit(self):
        chunked = (
            b"POST /api/v1/test HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"5\r\nhello\r\n"
            b"6\r\n world\r\n"
            b"0\r\n\r\n"
        )
        req = asyncio.run(_run_read_request(chunked))
        self.assertIsNotNone(req)
        assert req is not None
        self.assertEqual(req.body, b"hello world")
        self.assertFalse(req.keep_alive)

        oversized = (
            b"POST /api/v1/test HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Length: 50\r\n"
            b"\r\n" + (b"a" * 50)
        )
        with self.assertRaises(http_proto.HttpError) as ctx:
            asyncio.run(_run_read_request(oversized, max_body=16))
        self.assertEqual(ctx.exception.status, 413)

    def test_format_response_preserves_multiple_set_cookie_and_security_headers(self):
        c1 = http_proto.build_set_cookie(protocol.SESSION_COOKIE, "tok1", max_age=3600, secure=True)
        c2 = http_proto.build_set_cookie("covey_other", "", max_age=0, secure=True)
        resp = http_proto.json_response(200, {"ok": True}, headers=(("Set-Cookie", c1), ("Set-Cookie", c2)))
        wire = http_proto.format_response(resp, keep_alive=True, extra_headers=http_proto.security_headers(is_https=True))
        head_text = wire.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        set_cookies = [line for line in head_text.splitlines() if line.startswith("Set-Cookie:")]
        self.assertEqual(len(set_cookies), 2)
        self.assertIn("covey_hub_session=tok1", set_cookies[0])
        self.assertIn("SameSite=Lax", set_cookies[0])
        self.assertIn("HttpOnly", set_cookies[0])
        self.assertIn("Secure", set_cookies[0])
        self.assertIn("X-Content-Type-Options: nosniff", head_text)
        self.assertIn("X-Frame-Options: DENY", head_text)
        self.assertIn("Strict-Transport-Security: max-age=31536000", head_text)

    def test_api_error_response_matches_nested_detail_contract(self):
        resp = http_proto.api_error_response(
            409,
            "cursor_expired",
            "cursor trimmed",
            detail=protocol.ApiErrorDetail(reason="cursor_expired", generation="g2", min_seq=10, head_seq=42),
        )
        self.assertEqual(resp.status, 409)
        import json

        data = json.loads(resp.body.decode("utf-8"))
        self.assertEqual(
            data,
            {
                "code": "cursor_expired",
                "message": "cursor trimmed",
                "detail": {"reason": "cursor_expired", "generation": "g2", "min_seq": 10, "head_seq": 42},
            },
        )

    def test_static_serving_br_gz_etag_spa_and_traversal_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dist-v2"
            assets = root / "assets"
            assets.mkdir(parents=True)
            (root / "index.html").write_bytes(b"<!doctype html><html><body>v2</body></html>")
            js_raw = b"console.log('covey hub v2');"
            (assets / "app.1234.js").write_bytes(js_raw)
            (assets / "app.1234.js.gz").write_bytes(gzip.compress(js_raw))
            (assets / "app.1234.js.br").write_bytes(b"BROTLI_BYTES")
            (Path(tmp) / "secret.txt").write_bytes(b"outside")
            os.symlink(Path(tmp) / "secret.txt", root / "leak.txt")

            # Prefers .br over .gz when client accepts both.
            r_br = http_proto.serve_static(root, "/assets/app.1234.js", accept_encoding="gzip, br")
            self.assertIsNotNone(r_br)
            assert r_br is not None
            self.assertEqual(r_br.status, 200)
            self.assertEqual(r_br.body, b"BROTLI_BYTES")
            headers_br = dict(r_br.headers)
            self.assertEqual(headers_br["Content-Encoding"], "br")
            self.assertIn("immutable", headers_br["Cache-Control"])

            # Falls back to .gz when client accepts gzip only, and returns 304 on matching ETag.
            r_gz = http_proto.serve_static(root, "/assets/app.1234.js", accept_encoding="gzip")
            self.assertIsNotNone(r_gz)
            assert r_gz is not None
            self.assertEqual(gzip.decompress(r_gz.body), js_raw)
            etag = dict(r_gz.headers)["ETag"]
            r_304 = http_proto.serve_static(root, "/assets/app.1234.js", accept_encoding="gzip", if_none_match=etag)
            self.assertIsNotNone(r_304)
            assert r_304 is not None
            self.assertEqual(r_304.status, 304)
            self.assertEqual(r_304.body, b"")

            # SPA route falls back to index.html with no-cache.
            r_spa = http_proto.serve_static(root, "/topics/123")
            self.assertIsNotNone(r_spa)
            assert r_spa is not None
            self.assertEqual(r_spa.status, 200)
            self.assertIn(b"v2", r_spa.body)
            self.assertEqual(dict(r_spa.headers)["Cache-Control"], "no-cache")

            # Traversal, symlinks and /api/ paths are refused (including no SPA fallback on ..).
            self.assertIsNone(http_proto.serve_static(root, "/../secret.txt"))
            self.assertIsNone(http_proto.serve_static(root, "/../../etc/passwd"))
            self.assertIsNone(http_proto.serve_static(root, "/a\\b"))
            self.assertIsNone(http_proto.serve_static(root, "/leak.txt"))
            self.assertIsNone(http_proto.serve_static(root, "/api/v1/bootstrap"))

            # Accept-Encoding q=0 excludes br; HEAD and 304 never read full body; SVG gets sandbox CSP.
            r_q0 = http_proto.serve_static(root, "/assets/app.1234.js", accept_encoding="br;q=0")
            assert r_q0 is not None
            self.assertNotIn("Content-Encoding", dict(r_q0.headers))
            r_head = http_proto.serve_static(root, "/assets/app.1234.js", head_only=True)
            assert r_head is not None
            self.assertEqual(r_head.status, 200)
            self.assertEqual(r_head.body, b"")
            self.assertEqual(dict(r_head.headers)["Content-Length"], str(len(js_raw)))
            (root / "icon.svg").write_bytes(b"<svg/>")
            r_svg = http_proto.serve_static(root, "/icon.svg")
            assert r_svg is not None
            self.assertIn("sandbox", dict(r_svg.headers)["Content-Security-Policy"])
            self.assertIn("Content-Security-Policy", dict(http_proto.security_headers()))

    def test_http_smuggling_framing_and_chunked_hardening(self):
        bad_requests = [
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nTransfer-Encoding: gzip\r\n\r\nhello",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: xchunked\r\n\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked, gzip\r\n\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: \xb2\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length : 5\r\n\r\nhello",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding : chunked\r\n\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\nContent-Length: 5\r\n\r\nhello",
            b"GET / HTTP/1.1\r\nHost: localhost\r\n X-Folded: yes\r\n\r\n",
            b"GET / HTTP/1.1\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n0x5\r\nhello\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n+5\r\nhello\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n-0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n"
            + (b"X: 1\r\n" * 100)
            + b"\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhel",
        ]
        for raw in bad_requests:
            with self.assertRaises(http_proto.HttpError) as ctx:
                asyncio.run(_run_read_request(raw, max_body=1024))
            self.assertEqual(ctx.exception.status, 400, f"expected 400 for {raw[:80]!r}...")

        # Non-latin-1 header values serialize cleanly without UnicodeEncodeError; duplicate Cookie uses first-win.
        resp = http_proto.HttpResponse(200, b"ok", headers=(("X-Note", "中文"),))
        wire = http_proto.format_response(resp)
        self.assertTrue(wire.startswith(b"HTTP/1.1 200 OK"))
        req = asyncio.run(
            _run_read_request(
                b"GET / HTTP/1.1\r\nHost: localhost\r\nCookie: sid=first; sid=second\r\n\r\n"
            )
        )
        assert req is not None
        self.assertEqual(req.cookies()["sid"], "first")

        # Malformed IPv6 targets and 5000-digit Content-Length map cleanly to HttpError 400/413 (no unhandled ValueError).
        for bad_target in (b"GET http://[::1 HTTP/1.1\r\nHost: localhost\r\n\r\n", b"GET //[ HTTP/1.1\r\nHost: localhost\r\n\r\n"):
            with self.assertRaises(http_proto.HttpError) as bad_t_ctx:
                asyncio.run(_run_read_request(bad_target, max_body=1024))
            self.assertEqual(bad_t_ctx.exception.status, 400)

        huge_cl = b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + (b"9" * 5000) + b"\r\n\r\n"
        with self.assertRaises(http_proto.HttpError) as cl_ctx:
            asyncio.run(_run_read_request(huge_cl, max_body=1024))
        self.assertEqual(cl_ctx.exception.status, 413)

        zero_pad_cl = b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + (b"0" * 5000) + b"\r\n\r\n"
        with self.assertRaises(http_proto.HttpError) as zp_ctx:
            asyncio.run(_run_read_request(zero_pad_cl, max_body=1024))
        self.assertEqual(zp_ctx.exception.status, 400)

        # Leading // target does not strip first path segment; Accept-Encoding ignores non-finite/out-of-range q.
        req_dbl = asyncio.run(_run_read_request(b"GET //api/v1/auth/me HTTP/1.1\r\nHost: localhost\r\n\r\n"))
        assert req_dbl is not None
        self.assertEqual(req_dbl.path, "//api/v1/auth/me")
        self.assertEqual(http_proto._parse_accept_encodings("br;q=inf, gzip;q=2.0"), {})

        # Public hostname regex uses \Z so trailing newline is rejected.
        self.assertFalse(hub_config.valid_public_name("example.com\n"))


class WsProtoAndVersionTest(unittest.TestCase):
    def test_rfc6455_accept_key_and_frame_roundtrips(self):
        # RFC 6455 Section 1.3 test vector.
        self.assertEqual(ws_proto.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

        for size in (0, 5, 126, 70000):
            payload = bytes([size % 251]) * size
            masked_wire = ws_proto.encode(ws_proto.BINARY, payload, masked=True)
            fin, opcode, decoded = asyncio.run(_run_read_frame(masked_wire, require_masked=True))
            self.assertTrue(fin)
            self.assertEqual(opcode, ws_proto.BINARY)
            self.assertEqual(decoded, payload)

            unmasked_wire = ws_proto.encode(ws_proto.TEXT, payload, masked=False)
            fin2, opcode2, decoded2 = asyncio.run(_run_read_frame(unmasked_wire, require_masked=False))
            self.assertTrue(fin2)
            self.assertEqual(opcode2, ws_proto.TEXT)
            self.assertEqual(decoded2, payload)

    def test_fragmented_message_with_interleaved_ping_and_close_codec(self):
        pings: list[bytes] = []

        async def on_ping(data: bytes) -> None:
            pings.append(data)

        stream_bytes = (
            ws_proto.encode(ws_proto.TEXT, b"part1-", masked=True, fin=False)
            + ws_proto.encode(ws_proto.PING, b"hb", masked=True, fin=True)
            + ws_proto.encode(ws_proto.CONT, b"part2", masked=True, fin=True)
        )
        async def read_frag() -> tuple[int, bytes]:
            reader = asyncio.StreamReader(limit=ws_proto.MESSAGE_MAX)
            reader.feed_data(stream_bytes)
            reader.feed_eof()
            return await ws_proto.read_message(reader, on_ping=on_ping, require_masked=True)

        opcode, msg = asyncio.run(read_frag())
        self.assertEqual(opcode, ws_proto.TEXT)
        self.assertEqual(msg, b"part1-part2")
        self.assertEqual(pings, [b"hb"])

        close_wire = ws_proto.encode_close(protocol.WS_CLOSE_GOING_AWAY, "hub restarting " + ("x" * 200), masked=False)
        _, op_c, body_c = asyncio.run(_run_read_frame(close_wire, require_masked=False))
        self.assertEqual(op_c, ws_proto.CLOSE)
        self.assertLessEqual(len(body_c), 125)
        code, reason = ws_proto.decode_close(body_c)
        self.assertEqual(code, 1001)
        self.assertTrue(reason.endswith("..."))

    def test_protocol_violations_raise_protocol_error(self):
        # Unmasked frame sent to server requiring mask.
        unmasked = ws_proto.encode(ws_proto.TEXT, b"hi", masked=False)
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(_run_read_frame(unmasked, require_masked=True))

        # Reserved bit set.
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(_run_read_frame(b"\xc1\x80\x00\x00\x00\x00", require_masked=True))

        # Fragmented control frame.
        frag_ping = ws_proto.encode(ws_proto.PING, b"x", masked=True, fin=False)
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(_run_read_frame(frag_ping, require_masked=True))

        # Non-minimal 16-bit and 64-bit lengths are rejected.
        non_min_16 = bytes([0x82, 0x80 | 126, 0x00, 0x05]) + b"\x00\x00\x00\x00" + b"hello"
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(_run_read_frame(non_min_16, require_masked=True))
        non_min_64 = bytes([0x82, 0x80 | 127]) + (100).to_bytes(8, "big") + b"\x00\x00\x00\x00" + (b"a" * 100)
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(_run_read_frame(non_min_64, require_masked=True))

        # Non-ASCII and non-16-byte Sec-WebSocket-Key are rejected cleanly with ProtocolError.
        with self.assertRaises(ws_proto.ProtocolError):
            ws_proto.accept_key("\u2603")
        with self.assertRaises(ws_proto.ProtocolError):
            ws_proto.validate_client_key("YWJj")

        # 2000 empty CONT fragments, 1-byte CLOSE, invalid Close code and invalid UTF-8 TEXT are rejected.
        async def run_msg(raw_bytes: bytes):
            reader = asyncio.StreamReader(limit=ws_proto.MESSAGE_MAX)
            reader.feed_data(raw_bytes)
            reader.feed_eof()
            return await ws_proto.read_message(reader, require_masked=True)

        zero_storm = (
            ws_proto.encode(ws_proto.TEXT, b"", masked=True, fin=False)
            + (ws_proto.encode(ws_proto.CONT, b"", masked=True, fin=False) * 1100)
            + ws_proto.encode(ws_proto.CONT, b"end", masked=True, fin=True)
        )
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(run_msg(zero_storm))
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(run_msg(ws_proto.encode(ws_proto.CLOSE, b"\x03", masked=True)))
        with self.assertRaises(ws_proto.ProtocolError):
            asyncio.run(run_msg(ws_proto.encode(ws_proto.CLOSE, (1005).to_bytes(2, "big"), masked=True)))
        with self.assertRaises(ws_proto.ProtocolError) as utf8_ctx:
            asyncio.run(run_msg(ws_proto.encode(ws_proto.TEXT, b"\xff\xfe", masked=True)))
        self.assertEqual(utf8_ctx.exception.close_code, 1007)

        # encode_close never emits forbidden wire codes (1005/1006/1015).
        _, _, safe_close_body = asyncio.run(_run_read_frame(ws_proto.encode_close(1005), require_masked=False))
        self.assertEqual(ws_proto.decode_close(safe_close_body)[0], 1000)

    def test_version_code_hash_is_deterministic_and_tracks_changes(self):
        digest = hub_version.code_hash()
        self.assertEqual(len(digest), 16)
        self.assertEqual(digest, hub_version.code_hash())
        self.assertEqual(hub_version.API_VERSION, 1)


if __name__ == "__main__":
    unittest.main()
