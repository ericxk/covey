"""Unified model gateway protocol bridges, BusyTransport/quota_hold integration, four-Harness wiring, and Claude availability."""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support

support.ensure_acme_gateway()

from covey.app import availability, launch_models
from covey.backends.agy import bridge as agy_bridge
from covey.backends.claude import argv as claude_argv, bridge as claude_bridge, upstream as claude_upstream
from covey.backends.codex import gateway as codex_gateway
from covey.backends.dsh import bridge as dsh_bridge
from covey.backends.gateway import connection
from covey.backends.gateway.bridges import (
    AnthropicResponsesBridge,
    GeminiResponsesBridge,
    ModelSpec,
    PassthroughRelay,
    ResponsesUpstream,
    _PassthroughRelay,
    decode_thought_signature,
    encode_thought_signature,
)
from covey.backends.gateway.catalog import PLACEHOLDER_KEY, gateway_relay
from covey.backends.gateway.relay import (DROPPED, GEMINI_BLOCKED, BusyTransport, read_http_body, reset_connection,
                                          sse_event, stream_failure)
from covey.core import gateways, quota_hold
from covey.core.harness import BridgeContext, RunRequest
from covey.core.http_upstream import opener as build_opener
from covey.core.serving import LoopbackServer


def _http_call(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    http = build_opener(direct=True)
    try:
        with http.open(req, timeout=10) as resp:
            return int(resp.status), resp.read(), dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read(), dict(exc.headers.items())


def _sse_bytes(events: list[dict]) -> bytes:
    chunks = []
    for ev in events:
        chunks.append(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
    chunks.append(b"data: [DONE]\n\n")
    return b"".join(chunks)


def _send_bytes(handler, status: int, content_type: str, data: bytes, extra_headers: dict | None = None) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    for k, v in (extra_headers or {}).items():
        handler.send_header(k, v)
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(data)
    handler.close_connection = True


def _sample_responses_sse(text: str = "Hello world", thinking: str = "step 1", enc: str = "enc-sig-1",
                          tool_call: tuple[str, str, dict] | None = None) -> bytes:
    reasoning_item = {
        "type": "reasoning", "id": "rs_1", "encrypted_content": enc,
        "summary": [{"type": "summary_text", "text": thinking}],
    }
    message_item = {
        "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": text}],
    }
    output_items: list[dict] = [reasoning_item, message_item]
    events: list[dict] = [
        {"type": "response.created", "response": {"id": "resp_1", "status": "in_progress"}},
        {"type": "response.output_item.added", "item": {"type": "reasoning", "id": "rs_1", "summary": []}},
        {"type": "response.reasoning_summary_text.delta", "delta": thinking},
        {"type": "response.output_item.done", "item": reasoning_item},
        {"type": "response.output_text.delta", "delta": text},
    ]
    if tool_call:
        call_id, name, args = tool_call
        fc_item = {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(args)}
        output_items.append(fc_item)
        events.append({"type": "response.output_item.done", "item": fc_item})
    events.append({
        "type": "response.completed",
        "response": {
            "id": "resp_1", "status": "completed", "output": output_items,
            "usage": {"input_tokens": 20, "output_tokens": 12, "input_tokens_details": {"cached_tokens": 5}},
        },
    })
    return _sse_bytes(events)


def _stream_post(base_url: str, path: str, payload: dict, *, hang_up_after: bytes = b""):
    """POST and read the streamed answer to its end: ``(status, bytes read, the reset that ended it or None)``. With
    ``hang_up_after``, the client closes the connection once it has read those bytes."""
    conn = http.client.HTTPConnection(base_url.split("//", 1)[1], timeout=10)
    conn.request("POST", path, body=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    got = b""
    with conn.getresponse() as resp:  # Connection: close hands the socket to the response.
        try:
            while chunk := resp.read1(65536):
                got += chunk
                if hang_up_after and hang_up_after in got:
                    break
        except ConnectionResetError as exc:
            return resp.status, got, exc
        return resp.status, got, None


def _keepalive_threads(name: str = "gemini-keepalive") -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == name and t.is_alive()]


def _ctx(root: Path, **overrides) -> BridgeContext:
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    fields = dict(
        profile="unit", workspace_name="ws", default_workdir=root, workdir=root, state_dir=state,
        history_path=state / "history.jsonl", session_path=state / "session", sessions_dir=state / "sessions",
        model="", effort="high", timeout=0, backend_cmd=["claude"], skip_permissions=True, options={},
    )
    fields.update(overrides)
    return BridgeContext(**fields)


class ResponsesBridgeCoreTests(unittest.TestCase):
    def test_anthropic_bridge_streaming_non_streaming_tools_thinking_and_encrypted_retry(self):
        seen: list[tuple[dict, dict]] = []
        tokens = iter(["tok-1", "tok-2", "tok-3"])

        def fake_upstream(handler, body):
            payload = json.loads((body or b"{}").decode("utf-8"))
            seen.append((dict(handler.headers.items()), payload))
            # Reject first request if encrypted reasoning is present, verifying single retry strips reasoning items.
            if len(seen) == 1 and any(isinstance(it, dict) and it.get("type") == "reasoning" for it in payload.get("input") or []):
                _send_bytes(handler, 400, "application/json",
                            json.dumps({"error": {"message": "invalid_encrypted_content"}}).encode("utf-8"))
                return
            sse = _sample_responses_sse(text="Answer!", thinking="plan", enc="enc-abc",
                                        tool_call=("call_7", "read_file", {"path": "a.py"}))
            _send_bytes(handler, 200, "text/event-stream", sse)

        specs = [ModelSpec(id="gpt-test", display_name="GPT Test", upstream_id="upstream/gpt-test-raw")]
        with LoopbackServer(fake_upstream, "fake-responses", read_body=read_http_body, verbs=("POST",)) as up:
            upstream = ResponsesUpstream(
                up.base_url, token_loader=lambda: next(tokens, "tok-last"),
                headers={"X-Custom": "yes"}, responses_path="/responses",
            )
            bridge = AnthropicResponsesBridge(upstream, specs, default_model="gpt-test", default_effort="high")
            with LoopbackServer(bridge.handle, "anth-bridge", read_body=read_http_body, verbs=("GET", "POST")) as srv:
                status, raw, _ = _http_call(srv.base_url + "/v1/models")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["data"][0]["id"], "gpt-test")

                status, raw, _ = _http_call(srv.base_url + "/v1/messages/count_tokens", "POST",
                                            {"model": "gpt-test", "messages": [{"role": "user", "content": "hello world"}]})
                self.assertEqual(status, 200)
                self.assertGreater(json.loads(raw)["input_tokens"], 0)

                # Non-streaming with prior thinking signature + tool_result + image triggers encrypted retry once.
                prior_sig = encode_thought_signature(reasoning={"id": "rs_bad", "encrypted_content": "bad-enc", "summary": []})
                req_payload = {
                    "model": "gpt-test",
                    "stream": False,
                    "output_config": {"effort": "max"},
                    "system": [{"type": "text", "text": "Be concise."}],
                    "tools": [{"name": "read_file", "description": "Read", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}],
                    "messages": [
                        {"role": "assistant", "content": [
                            {"type": "thinking", "thinking": "old thought", "signature": prior_sig},
                            {"type": "tool_use", "id": "c1", "name": "read_file", "input": {"path": "x"}},
                        ]},
                        {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": "c1", "content": "file-data"},
                            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(b"png").decode()}},
                        ]},
                    ],
                }
                status, raw, _ = _http_call(srv.base_url + "/v1/messages", "POST", req_payload)
                self.assertEqual(status, 200)
                ans = json.loads(raw)
                self.assertEqual(ans["stop_reason"], "tool_use")
                self.assertEqual(ans["content"][0]["type"], "thinking")
                self.assertEqual(ans["content"][0]["thinking"], "plan")
                dec = decode_thought_signature(ans["content"][0]["signature"])
                self.assertEqual(dec["reasoning"]["encrypted_content"], "enc-abc")
                self.assertEqual(ans["content"][1], {"type": "text", "text": "Answer!"})
                self.assertEqual(ans["content"][2]["name"], "read_file")
                self.assertEqual(len(seen), 2)
                self.assertEqual(seen[0][1]["model"], "upstream/gpt-test-raw")
                self.assertEqual(seen[0][1]["reasoning"]["effort"], "max")
                self.assertEqual(seen[0][0].get("Authorization"), "Bearer tok-1")
                self.assertEqual(seen[0][0].get("X-Custom"), "yes")
                self.assertEqual(seen[1][0].get("Authorization"), "Bearer tok-2")
                self.assertFalse(any(it.get("type") == "reasoning" for it in seen[1][1]["input"]))

                # Streaming mode emits Anthropic SSE blocks.
                status, raw, _ = _http_call(srv.base_url + "/v1/messages", "POST",
                                            {"model": "gpt-test", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(status, 200)
                text = raw.decode("utf-8")
                self.assertIn("event: message_start", text)
                self.assertIn("thinking_delta", text)
                self.assertIn("signature_delta", text)
                self.assertIn("text_delta", text)
                self.assertIn("input_json_delta", text)
                self.assertIn("event: message_stop", text)

    def test_gemini_bridge_streaming_non_streaming_thought_signature_and_tools(self):
        seen: list[dict] = []

        def fake_upstream(handler, body):
            payload = json.loads((body or b"{}").decode("utf-8"))
            seen.append(payload)
            sse = _sample_responses_sse(text="Gemini reply", thinking="deep thought", enc="enc-gem-9",
                                        tool_call=("fc_1", "lookup", {"q": "covey"}))
            _send_bytes(handler, 200, "text/event-stream", sse)

        specs = [ModelSpec(id="gem-pro", display_name="Gem Pro", max_tokens=1048576, upstream_id="raw/gem-pro")]
        with LoopbackServer(fake_upstream, "fake-responses", read_body=read_http_body, verbs=("POST",)) as up:
            upstream = ResponsesUpstream(up.base_url, token_loader=lambda: "gem-tok", responses_path="/responses")
            bridge = GeminiResponsesBridge(upstream, specs, default_model="gem-pro", default_effort="high")
            with LoopbackServer(bridge.handle, "gem-bridge", read_body=read_http_body, verbs=("GET", "POST")) as srv:
                status, raw, _ = _http_call(srv.base_url + "/v1beta/models")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["models"][0]["inputTokenLimit"], 1048576)

                status, raw, _ = _http_call(srv.base_url + "/v1beta/models/gem-pro:countTokens", "POST",
                                            {"contents": [{"role": "user", "parts": [{"text": "hello"}]}]})
                self.assertEqual(status, 200)
                self.assertGreater(json.loads(raw)["totalTokens"], 0)

                sig = encode_thought_signature(reasoning={"id": "rs_prev", "encrypted_content": "enc_prev", "summary": []})
                self.assertEqual(decode_thought_signature(sig)["reasoning"]["encrypted_content"], "enc_prev")
                gem_req = {
                    "systemInstruction": {"parts": [{"text": "System note"}]},
                    "generationConfig": {"thinkingConfig": {"thinkingLevel": "LOW"}},
                    "tools": [{"functionDeclarations": [{"name": "lookup", "description": "Search", "parameters": {"type": "OBJECT", "properties": {"q": {"type": "STRING"}}}}]}],
                    "contents": [
                        {"role": "model", "parts": [{"thought": True, "text": "prev", "thoughtSignature": sig}]},
                        {"role": "user", "parts": [{"text": "find it"}]},
                    ],
                }
                status, raw, _ = _http_call(srv.base_url + "/v1beta/models/gem-pro:generateContent", "POST", gem_req)
                self.assertEqual(status, 200)
                body = json.loads(raw)
                parts = body["candidates"][0]["content"]["parts"]
                self.assertTrue(parts[0]["thought"])
                self.assertEqual(parts[1]["text"], "Gemini reply")
                self.assertEqual(decode_thought_signature(parts[1]["thoughtSignature"])["reasoning"]["encrypted_content"], "enc-gem-9")
                self.assertEqual(parts[2]["functionCall"]["name"], "lookup")
                self.assertEqual(seen[0]["model"], "raw/gem-pro")
                self.assertEqual(seen[0]["reasoning"]["effort"], "low")

                # Streaming SSE endpoint
                status, raw, _ = _http_call(srv.base_url + "/v1beta/models/gem-pro:streamGenerateContent?alt=sse", "POST",
                                            {"contents": [{"role": "user", "parts": [{"text": "stream"}]}]})
                self.assertEqual(status, 200)
                self.assertIn("Gemini reply", raw.decode("utf-8"))

    def test_bridge_and_passthrough_share_busy_retry_and_quota_hold(self):
        self.assertIs(_PassthroughRelay, PassthroughRelay)
        with tempfile.TemporaryDirectory() as td:
            gw = gateways.parse("qgw", {
                "display": "QGW", "prefix": "qgw/", "base_url": "http://127.0.0.1:1",
                "key_env": "QGW_KEY", "protocols": ["openai-responses"], "quota_pattern": "daily quota exceeded",
            }, "")
            hold = quota_hold.Hold(Path(td), gw)
            calls = {"n": 0}
            seen_busy = []

            def flaky_upstream(handler, body):
                calls["n"] += 1
                if calls["n"] == 1:
                    # 429 capacity retry -> BusyTransport retries automatically.
                    _send_bytes(handler, 429, "application/json",
                                json.dumps({"error": {"code": "too_many_requests", "message": "busy"}}).encode("utf-8"))
                    return
                if calls["n"] == 2:
                    _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="recovered!"))
                    return
                # 3rd call hits 403 daily quota with reset timestamp -> triggers quota_hold!
                _send_bytes(handler, 403, "application/json",
                            json.dumps({"error": {"message": "daily quota exceeded. Resets at 2099-01-01T00:00:00Z"}}).encode("utf-8"))

            with LoopbackServer(flaky_upstream, "flaky-resp", read_body=read_http_body, verbs=("POST",)) as up:
                transport = BusyTransport(window=10, show_after=0, note_every=0,
                                          notify=seen_busy.append, name="qgw", display="QGW", hold=hold)
                try:
                    upstream = ResponsesUpstream(up.base_url, token_loader=lambda: "k", transport=transport, responses_path="/responses")
                    bridge = AnthropicResponsesBridge(upstream, [ModelSpec("m1", "M1")], default_model="m1")
                    with LoopbackServer(bridge.handle, "anth-busy", read_body=read_http_body, verbs=("POST",)) as srv:
                        # 1st client call rides out the 429 and succeeds on upstream call #2.
                        status, raw, _ = _http_call(srv.base_url + "/v1/messages", "POST",
                                                    {"model": "m1", "stream": False, "messages": [{"role": "user", "content": "hi"}]})
                        self.assertEqual(status, 200)
                        self.assertEqual(json.loads(raw)["content"][1]["text"], "recovered!")
                        self.assertEqual(calls["n"], 2)
                        self.assertTrue(any(b.state == "recovered" for b in seen_busy))

                        # 2nd client call hits 403 daily quota -> returns 402 and arms quota_hold.
                        status, raw, _ = _http_call(srv.base_url + "/v1/messages", "POST",
                                                    {"model": "m1", "stream": False, "messages": [{"role": "user", "content": "hi2"}]})
                        self.assertEqual(status, 402)
                        self.assertEqual(calls["n"], 3)

                        # 3rd client call is short-circuited locally by quota_hold without hitting upstream!
                        status, raw, _ = _http_call(srv.base_url + "/v1/messages", "POST",
                                                    {"model": "m1", "stream": False, "messages": [{"role": "user", "content": "hi3"}]})
                        self.assertEqual(status, 402)
                        self.assertEqual(calls["n"], 3)
                finally:
                    transport.close()

    def test_bridges_end_a_cut_off_stream_with_an_error_and_a_content_block_as_an_invalid_request(self):
        blocked = "Request blocked due to prohibited content guidelines"
        delta = {"type": "response.output_text.delta", "delta": "Hel"}
        replies = {
            # Cut off after its first words, no response.completed: an error, not an answer that looks whole.
            "cut": (200, "text/event-stream", _sse_bytes([{"type": "response.created"}, delta])[:-len(b"data: [DONE]\n\n")]),
            # Blocked once the words began: an in-stream invalid request.
            "late": (200, "text/event-stream", _sse_bytes([delta, {"type": "response.failed", "response": {
                "error": {"code": "PROHIBITED_CONTENT", "message": blocked}}}])),
            # Blocked before any byte (a 500 that says so): a 400, sent upstream once.
            "early": (500, "application/json", json.dumps({"error": {"code": 500, "message": blocked}}).encode()),
        }
        calls = []

        def upstream(handler, body):
            case = json.loads(body)["input"][0]["content"][0]["text"]
            calls.append(case)
            _send_bytes(handler, *replies[case])

        def ask(srv, case, stream, gemini=False):
            if gemini:
                action = "streamGenerateContent" if stream else "generateContent"
                return _http_call(f"{srv.base_url}/v1beta/models/m1:{action}", "POST",
                                  {"contents": [{"role": "user", "parts": [{"text": case}]}]})
            return _http_call(srv.base_url + "/v1/messages", "POST",
                              {"model": "m1", "stream": stream, "messages": [{"role": "user", "content": case}]})

        with LoopbackServer(upstream, "cut-resp", read_body=read_http_body, verbs=("POST",)) as up:
            transport = BusyTransport(name="g", display="G")
            self.addCleanup(transport.close)
            spec = [ModelSpec("m1", "M1")]
            upstream_client = ResponsesUpstream(up.base_url, transport=transport, responses_path="/responses")
            anthropic = AnthropicResponsesBridge(upstream_client, spec, default_model="m1")
            gemini = GeminiResponsesBridge(upstream_client, spec, default_model="m1")
            with LoopbackServer(anthropic.handle, "anth-cut", read_body=read_http_body, verbs=("POST",)) as a_srv, \
                    LoopbackServer(gemini.handle, "gem-cut", read_body=read_http_body, verbs=("POST",)) as g_srv:
                status, raw, _ = ask(a_srv, "cut", True)
                self.assertEqual(status, 200)
                self.assertIn('"delta": {"type": "text_delta", "text": "Hel"}', raw.decode())
                self.assertIn('"type": "api_error", "message": "Upstream stream failed:', raw.decode())
                self.assertNotIn("message_stop", raw.decode())
                status, raw, _ = ask(a_srv, "late", True)
                self.assertIn('event: error\ndata: {"type": "error", "error": {"type": "invalid_request_error", '
                              f'"message": "{blocked}"}}}}', raw.decode())
                status, raw, _ = ask(a_srv, "late", False)
                self.assertEqual((status, json.loads(raw)["error"]["type"]), (400, "invalid_request_error"))
                # agy keeps a Gemini stream that closes cleanly as a whole answer even after an error chunk; it ends
                # the turn as a safety block on a SAFETY finish.
                status, raw, _ = ask(g_srv, "late", True, gemini=True)
                last = json.loads(raw.decode().strip().split("\n\n")[-1][len("data: "):])
                self.assertEqual(last, {**GEMINI_BLOCKED, "modelVersion": "m1"})
                self.assertNotIn('"error"', raw.decode())
                status, raw, _ = ask(g_srv, "cut", False, gemini=True)
                self.assertEqual((status, json.loads(raw)["error"]["status"]), (500, "INTERNAL"))
                calls.clear()
                for srv, gem in ((a_srv, False), (g_srv, True)):
                    status, raw, _ = ask(srv, "early", False, gemini=gem)
                    error = json.loads(raw)["error"]
                    self.assertEqual((status, error["message"]), (400, f"Upstream error (400): {blocked}"))
                    self.assertEqual(error["status"] if gem else error["type"], "INVALID_ARGUMENT" if gem else "invalid_request_error")
                self.assertEqual(calls, ["early", "early"])  # Never sent again.

    def test_passthrough_relay_resets_a_gemini_stream_the_upstream_broke_off(self):
        logs = []

        def upstream(handler, body):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(b'data: {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}\n\n')
            handler.wfile.flush()
            reset_connection(handler)

        with LoopbackServer(upstream, "gem-native", read_body=read_http_body, verbs=("POST",)) as up:
            relay = PassthroughRelay(up.base_url, spent_format="gemini", log=logs.append)
            with LoopbackServer(relay.handle, "gem-pass", read_body=read_http_body, verbs=("POST",)) as srv:
                status, got, reset = _stream_post(srv.base_url, "/v1beta/models/m1:streamGenerateContent?alt=sse",
                                                  {"contents": []})
        self.assertEqual(status, 200)
        self.assertIsInstance(reset, ConnectionResetError)  # Not a clean close agy would keep as a whole answer.
        self.assertNotIn(b'"error"', got)
        self.assertEqual(logs[0], "passthrough POST /v1beta/models/m1:streamGenerateContent "
                                  "upstream dropped mid-answer: ConnectionResetError")
        # On the Gemini wire a block is a SAFETY finish; a break-off has no event, only the reset.
        self.assertEqual(stream_failure("gemini", "blocked", blocked=True), sse_event("", GEMINI_BLOCKED))
        with self.assertRaises(ValueError):
            stream_failure("gemini", "dropped", blocked=False)

    def test_passthrough_relay_ends_a_stream_closed_before_its_last_event(self):
        """A clean close is no answer's end on its own. Claude Code gets an api_error it tries again; agy, which keeps
        a Gemini stream that closes cleanly as a whole answer, a reset. A stream that got to its last event (on the
        Anthropic wire message_delta is one, Claude Code keeps its stop_reason) passes as it came."""
        start = sse_event("message_start", {"type": "message_start", "message": {"id": "msg_1"}})
        delta = sse_event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                  "delta": {"type": "text_delta", "text": "Hel"}})
        msg_delta = sse_event("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
        text = b'data: {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}\r\n\r\n'
        finish = b'data: {"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}\r\n\r\n'
        ended_early = "upstream ended early: the stream closed before its last event"
        cases = [
            ("anthropic", "/v1/messages", start + delta,
             start + delta + stream_failure("anthropic", DROPPED, blocked=False)),
            ("anthropic", "/v1/messages", start + delta + msg_delta, start + delta + msg_delta),
            ("gemini", GEM_STREAM, text, None),  # Reset after the text.
            ("gemini", GEM_STREAM, text + finish, text + finish),
        ]
        for wire, path, sent, passed in cases:
            with self.subTest(wire=wire, whole=passed == sent):
                logs = []

                def upstream(handler, body, sent=sent):
                    handler.send_response(200)
                    handler.send_header("Content-Type", "Text/Event-Stream; charset=utf-8")  # Any case is one.
                    handler.send_header("Connection", "close")
                    handler.end_headers()
                    handler.wfile.write(sent)

                with LoopbackServer(upstream, "native-up", read_body=read_http_body, verbs=("POST",)) as up:
                    relay = PassthroughRelay(up.base_url, spent_format=wire, log=logs.append)
                    with LoopbackServer(relay.handle, "native-pass", read_body=read_http_body, verbs=("POST",)) as srv:
                        status, got, reset = _stream_post(srv.base_url, path, {"stream": True})
                self.assertEqual(status, 200)
                self.assertEqual(got, sent if passed is None else passed)
                self.assertEqual(type(reset), ConnectionResetError if passed is None else type(None))
                early = [line for line in logs if ended_early in line]
                self.assertEqual(len(early), int(passed != sent), logs)

    def test_passthrough_relay_optional_anthropic_normalization_and_model_rewrite(self):
        captured: list[tuple[dict, dict]] = []

        def fake_anth(handler, body):
            captured.append((dict(handler.headers.items()), json.loads(body.decode("utf-8"))))
            _send_bytes(handler, 200, "application/json",
                        json.dumps({"id": "msg_1", "type": "message", "content": [{"type": "text", "text": "ok"}]}).encode("utf-8"))

        with LoopbackServer(fake_anth, "fake-anth", read_body=read_http_body, verbs=("POST",)) as up:
            relay_norm = PassthroughRelay(
                up.base_url, token_loader=lambda: "fresh-secret", headers={"X-GW": "1"},
                normalize_anthropic=True, model_rewrite={"pub-m": "upstream-m"},
            )
            with LoopbackServer(relay_norm.handle, "pass-norm", read_body=read_http_body, verbs=("POST",)) as srv:
                body = {
                    "model": "pub-m",
                    "system": [
                        {"type": "text", "text": "x-anthropic-billing-header: cc_entrypoint=sdk-cli; cch=abc123;"},
                        {"type": "text", "text": "You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK."},
                    ],
                    "messages": [{"role": "user", "content": "hi"}],
                }
                status, _, _ = _http_call(
                    srv.base_url + "/v1/messages", "POST", body,
                    headers={
                        "User-Agent": "claude-cli/2.1.331 (external, sdk-cli)",
                        "Anthropic-Beta": "interleaved-thinking-2025-05-14",
                        "Authorization": "Bearer placeholder",
                    },
                )
                self.assertEqual(status, 200)
                hdrs, sent = captured[0]
                self.assertEqual(hdrs.get("Authorization"), "Bearer fresh-secret")
                self.assertEqual(hdrs.get("X-Gw") or hdrs.get("X-GW"), "1")
                self.assertIn("(external, cli)", hdrs.get("User-Agent", ""))
                self.assertIn("fallback-credit-2026-06-01", hdrs.get("Anthropic-Beta", ""))
                self.assertEqual(sent["model"], "upstream-m")
                self.assertIn("cc_entrypoint=cli", sent["system"][0]["text"])
                self.assertIn("cch=abc123", sent["system"][0]["text"])
                self.assertEqual(sent["system"][1]["text"], "You are Claude Code, Anthropic's official CLI for Claude.")

            # With normalize_anthropic=False, sdk-cli headers and body stay untouched.
            relay_plain = PassthroughRelay(up.base_url, token_loader=lambda: "fresh-secret", normalize_anthropic=False)
            with LoopbackServer(relay_plain.handle, "pass-plain", read_body=read_http_body, verbs=("POST",)) as srv:
                status, _, _ = _http_call(
                    srv.base_url + "/v1/messages", "POST",
                    {"model": "pub-m", "system": [{"type": "text", "text": "cc_entrypoint=sdk-cli"}], "messages": []},
                    headers={"User-Agent": "claude-cli/2.1 (external, sdk-cli)"},
                )
                self.assertEqual(status, 200)
                hdrs, sent = captured[1]
                self.assertIn("(external, sdk-cli)", hdrs.get("User-Agent", ""))
                self.assertEqual(sent["system"][0]["text"], "cc_entrypoint=sdk-cli")


GEM_STREAM = "/v1beta/models/m1:streamGenerateContent?alt=sse"
GEM_ASK = {"contents": [{"role": "user", "parts": [{"text": "write it"}]}]}


def _sse_open(handler) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True


def _sse_write(handler, *events: dict) -> None:
    handler.wfile.write(b"".join(f"data: {json.dumps(ev)}\n\n".encode() for ev in events))
    handler.wfile.flush()


class GeminiStreamEndTests(unittest.TestCase):
    """agy (1.5.30) drops a Gemini stream silent for 5 minutes and keeps one that closes cleanly as a whole answer: the
    bridge keeps a quiet answer alive and ends one the upstream broke off with a reset, logged first."""

    TEXT = {"type": "response.output_text.delta", "delta": "Hel"}
    CALL = {"type": "response.output_item.done",
            "item": {"type": "function_call", "call_id": "fc_1", "name": "write_file", "arguments": "{}"}}

    def ask(self, upstream, **post):
        """``upstream`` behind a Gemini bridge, asked one streamGenerateContent: ``(status, bytes, reset, logs)``."""
        logs = []
        with LoopbackServer(upstream, "gem-up", read_body=read_http_body, verbs=("POST",)) as up:
            bridge = GeminiResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                           [ModelSpec("m1", "M1")], default_model="m1", log=logs.append)
            with LoopbackServer(bridge.handle, "gem-bridge", read_body=read_http_body, verbs=("POST",)) as srv:
                status, got, reset = _stream_post(srv.base_url, GEM_STREAM, GEM_ASK, **post)
                return status, got, reset, logs

    def test_a_quiet_answer_gets_keepalive_comments_and_ends_whole(self):
        def upstream(handler, body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"}, self.TEXT)
            for _ in range(4):  # Writing a tool call: events the Gemini wire has nothing to say for.
                time.sleep(0.1)
                _sse_write(handler, {"type": "response.function_call_arguments.delta", "delta": "x"})
            _sse_write(handler, self.CALL, {"type": "response.completed", "response": {
                "status": "completed", "output": [], "usage": {"input_tokens": 9, "output_tokens": 3}}})

        with mock.patch("covey.backends.gateway.bridges.KEEPALIVE_EVERY", 0.05):
            status, got, reset, logs = self.ask(upstream)
        self.assertEqual((status, reset), (200, None))
        text, call = got.index(b'"text": "Hel"'), got.index(b'"functionCall"')
        self.assertGreaterEqual(got[text:call].count(b"\n: keepalive\r\n\r\n"), 2, got)
        self.assertNotIn(b"keepalive", got[call:])
        self.assertIn(b'"finishReason": "STOP"', got[call:])
        self.assertEqual(len(logs), 1, logs)
        self.assertRegex(logs[0], r"^gemini_bridge stream finish=STOP model=m1 effort=high ms=\d+ sent_text=3 sent_calls=1 connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1$")
        self.assertEqual(_keepalive_threads(), [])  # Joined before the connection closed.

    def test_an_answer_the_upstream_broke_off_is_logged_then_reset(self):
        broken = {"type": "response.failed", "response": {"error": {"code": "server_error", "message": "upstream exploded"}}}
        ends = {
            "reset": (lambda handler: reset_connection(handler),
                      '{"code": "stream_dropped", "message": "upstream stream ended early (ConnectionResetError)"}'),
            "eof": (lambda handler: None, '{"code": "stream_dropped", "message": "upstream stream ended early"}'),
            "failed": (lambda handler: _sse_write(handler, broken), json.dumps(broken["response"]["error"])),
        }
        for name, (end, said) in ends.items():
            with self.subTest(name):
                def upstream(handler, body, end=end):
                    _sse_open(handler)
                    _sse_write(handler, {"type": "response.created"}, self.TEXT, self.CALL)
                    end(handler)

                status, got, reset, logs = self.ask(upstream)
                self.assertEqual(status, 200)
                self.assertIsInstance(reset, ConnectionResetError)
                self.assertIn(b'"functionCall"', got)
                self.assertNotIn(b"finishReason", got)
                self.assertNotIn(b'"error"', got)
                self.assertEqual(len(logs), 1, logs)
                self.assertRegex(logs[0], r"^gemini_bridge stream_failed model=m1 effort=high ms=\d+ sent_text=3 "
                                          r"sent_calls=1 connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1 end=reset error=")
                self.assertEqual(logs[0].split(" error=", 1)[1], said)
                self.assertEqual(_keepalive_threads(), [])

    def test_a_client_that_hangs_up_is_logged_and_its_keepalive_stops(self):
        hung_up = threading.Event()

        def upstream(handler, body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"}, self.TEXT)
            hung_up.wait(5)
            time.sleep(0.3)  # A keepalive meets the hang-up first: the words written after it are never counted.
            try:
                for _ in range(40):
                    time.sleep(0.05)
                    _sse_write(handler, {"type": "response.output_text.delta", "delta": "lo"})
            except OSError:
                return  # The bridge stopped reading once its client was gone.

        with mock.patch("covey.backends.gateway.bridges.KEEPALIVE_EVERY", 0.05):
            logs = []
            gone = threading.Event()

            def log(line):
                logs.append(line)
                if "client_gone" in line:
                    gone.set()

            with LoopbackServer(upstream, "gem-up", read_body=read_http_body, verbs=("POST",)) as up:
                bridge = GeminiResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                               [ModelSpec("m1", "M1")], default_model="m1", log=log)
                with LoopbackServer(bridge.handle, "gem-bridge", read_body=read_http_body, verbs=("POST",)) as srv:
                    status, got, _ = _stream_post(srv.base_url, GEM_STREAM, GEM_ASK, hang_up_after=b'"Hel"')
                    hung_up.set()
                    self.assertTrue(gone.wait(5), logs)
                    deadline = time.monotonic() + 5
                    while _keepalive_threads() and time.monotonic() < deadline:
                        time.sleep(0.01)
        self.assertEqual(status, 200)
        self.assertEqual(len(logs), 1, logs)
        self.assertTrue(re.match(r"^gemini_bridge client_gone model=m1 effort=high ms=\d+ sent_text=3 sent_calls=0 "
                                 r"connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1 "
                                 r"error=(BrokenPipeError|ConnectionResetError)$", logs[0]), logs)
        self.assertEqual(_keepalive_threads(), [])


    def test_the_logged_upstream_words_have_credentials_and_emails_hidden(self):
        def upstream(handler, body):
            _sse_open(handler)
            _sse_write(handler, self.TEXT, {"type": "response.failed", "response": {"error": {
                "code": "server_error", "message": "key Bearer sk-live-1234 of ops@example.com refused"}}})

        status, got, reset, logs = self.ask(upstream)
        self.assertIsInstance(reset, ConnectionResetError)
        said = logs[0].split(" error=", 1)[1]
        self.assertEqual(said, '{"code": "server_error", "message": "key Bearer [已隐藏] of <email> refused"}')


ANTH_ASK = {"model": "m1", "stream": True, "messages": [{"role": "user", "content": "write it"}]}


def _anthropic_events(raw: bytes) -> list[tuple[str, dict]]:
    """The ``(event, data)`` of an Anthropic stream, its pings left out."""
    out = []
    for block in raw.decode().split("\n\n"):
        if block.strip():
            fields = dict(line.split(": ", 1) for line in block.split("\n"))
            if fields["event"] != "ping":
                out.append((fields["event"], json.loads(fields["data"])))
    return out


class AnthropicStreamEndTests(unittest.TestCase):
    """Claude Code keeps an answer that ends on message_stop as the whole turn, and gives up on a stream silent for 10
    minutes: the bridge ends an answer the upstream did not finish on an error event (an invalid request when the
    upstream stopped it for its content), keeps a quiet answer alive with pings, and logs an answer that went wrong."""

    TEXT = {"type": "response.output_text.delta", "delta": "Hel"}
    CALL = [{"type": "response.output_item.added",
             "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Write"}},
            {"type": "response.function_call_arguments.delta", "delta": '{"path": "a.'}]
    USAGE = {"input_tokens": 9, "output_tokens": 3}

    def ask(self, upstream, *, stream=True, **post):
        """``upstream`` behind an Anthropic bridge, asked one message: ``(status, bytes, reset, logs)``."""
        logs = []
        with LoopbackServer(upstream, "anth-up", read_body=read_http_body, verbs=("POST",)) as up:
            bridge = AnthropicResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                              [ModelSpec("m1", "M1")], default_model="m1", log=logs.append)
            with LoopbackServer(bridge.handle, "anth-bridge", read_body=read_http_body, verbs=("POST",)) as srv:
                if not stream:
                    status, got, _ = _http_call(srv.base_url + "/v1/messages", "POST", {**ANTH_ASK, "stream": False})
                    return status, got, None, logs
                status, got, reset = _stream_post(srv.base_url, "/v1/messages", ANTH_ASK, **post)
                return status, got, reset, logs

    def test_an_incomplete_response_is_max_tokens_only_for_its_token_limit(self):
        """Before, any incomplete response ended on end_turn (tool_use once a tool call had started): Claude Code kept
        a reply the upstream stopped for its content as the whole turn."""
        content_stop = ("invalid_request_error", "Upstream response incomplete (content_filter)")
        cases = [
            # (events before, the reason): the stream's end, the non-streamed answer's status.
            ([self.TEXT], "content_filter", content_stop, 400),
            ([self.TEXT, *self.CALL], "content_filter", content_stop, 400),
            ([self.TEXT, *self.CALL], None, ("api_error", "Upstream response incomplete (no reason given)"), 500),
            ([self.TEXT], "server_shutdown", ("api_error", "Upstream response incomplete (server_shutdown)"), 500),
            ([self.TEXT, *self.CALL], "max_output_tokens", "max_tokens", 200),
        ]
        for before, reason, end, status_code in cases:
            with self.subTest(reason=reason, calls=len(before) > 1):
                details = {"reason": reason} if reason else None

                def upstream(handler, body, before=before, details=details):
                    _sse_open(handler)
                    _sse_write(handler, {"type": "response.created"}, *before, {
                        "type": "response.incomplete", "response": {
                            "status": "incomplete", "incomplete_details": details, "output": [], "usage": self.USAGE}})

                status, got, reset, logs = self.ask(upstream)
                self.assertEqual((status, reset), (200, None))  # Ended on an event, never with a reset.
                events = _anthropic_events(got)
                names = [name for name, _ in events]
                calls = int(len(before) > 1)
                if end == "max_tokens":
                    self.assertEqual(names[-3:], ["content_block_stop", "message_delta", "message_stop"])
                    self.assertEqual(events[-2][1]["delta"]["stop_reason"], "max_tokens")
                    self.assertRegex(logs[0], rf"^anthropic_bridge stream stop=max_tokens model=m1 effort=high ms=\d+ "
                                              rf"sent_text=3 sent_calls={calls} connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1$")
                else:
                    # The text closed first; a tool call the answer never finished is left open, never run.
                    self.assertEqual([data["index"] for name, data in events if name == "content_block_stop"], [0])
                    error = {"type": end[0], "message": end[1]}
                    self.assertEqual(events[-1], ("error", {"type": "error", "error": error}))
                    self.assertNotIn("message_stop", names)
                    self.assertNotIn("message_delta", names)
                    self.assertEqual(len(logs), 1, logs)
                    self.assertRegex(logs[0], rf"^anthropic_bridge stream_failed model=m1 effort=high ms=\d+ "
                                              rf"sent_text=3 sent_calls={calls} connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1 end={end[0]} "
                                              rf"error={re.escape(end[1])}$")
                status, got, _, logs = self.ask(upstream, stream=False)
                self.assertEqual(status, status_code)
                if end == "max_tokens":
                    self.assertEqual(json.loads(got)["stop_reason"], "max_tokens")
                else:
                    self.assertEqual(json.loads(got)["error"], {"type": end[0], "message": end[1]})
                    self.assertRegex(logs[0], rf"^anthropic_bridge non_stream_failed model=m1 effort=high "
                                              rf"status={status_code} ms=\d+ error=")

    def test_a_response_incomplete_event_is_read_as_incomplete_whatever_its_response_says(self):
        """Before, a response.incomplete whose response left out its status ended as end_turn, and one whose
        incomplete_details was not an object broke the stream off with neither an error nor message_stop."""
        cases = [
            ({"output": [], "incomplete_details": {"reason": "content_filter"}},
             ("invalid_request_error", "Upstream response incomplete (content_filter)"), 400),
            ({"status": "incomplete", "output": [], "incomplete_details": "server_shutdown"},  # The reason itself.
             ("api_error", "Upstream response incomplete (server_shutdown)"), 500),
        ]
        for response, end, status_code in cases:
            with self.subTest(response=response):
                def upstream(handler, body, response=response):
                    _sse_open(handler)
                    _sse_write(handler, {"type": "response.created"}, self.TEXT, *self.CALL,
                               {"type": "response.incomplete", "response": response})

                status, got, reset, _ = self.ask(upstream)
                self.assertEqual((status, reset), (200, None))
                self.assertEqual(_anthropic_events(got)[-1],
                                 ("error", {"type": "error", "error": {"type": end[0], "message": end[1]}}))
                status, got, _, _ = self.ask(upstream, stream=False)
                self.assertEqual((status, json.loads(got)["error"]), (status_code, {"type": end[0], "message": end[1]}))

    def test_a_tool_call_is_let_go_only_once_the_answer_goes_on_or_ends_whole(self):
        """Claude Code runs a tool once its block stops, before it reads the error after it: before, a call was closed
        as soon as the upstream finished it, so an answer that failed after it had the call run, then run again on the
        retry; a cut call was closed on the error, and Claude Code tried its half-written arguments."""
        rest = {"type": "response.function_call_arguments.delta", "delta": 'py"}'}
        done = {"type": "response.output_item.done", "item": {
            "type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Write",
            "arguments": '{"path": "a.py"}'}}
        second = [{"type": "response.output_item.added",
                   "item": {"type": "function_call", "id": "fc_2", "call_id": "call_2", "name": "Write"}},
                  {"type": "response.function_call_arguments.delta", "delta": '{"path": "b.'}]
        failed = {"type": "response.failed", "response": {"error": {"code": "server_error", "message": "boom"}}}
        completed = {"type": "response.completed",
                     "response": {"status": "completed", "output": [], "usage": self.USAGE}}
        cases = {
            # The events after the text: the blocks closed, the stream's last event.
            "cut": ([*self.CALL, failed], [0], "error"),
            "finished, then failed": ([*self.CALL, rest, done, failed], [0], "error"),
            "whole in its done event, then failed": ([done, failed], [0], "error"),
            "a second call cut": ([*self.CALL, rest, done, *second, failed], [0, 1], "error"),
            "finished, then completed": ([*self.CALL, rest, done, completed], [0, 1], "message_stop"),
            "whole in its done event, then completed": ([done, completed], [0, 1], "message_stop"),
            # Arguments after the call was whole are no part of it.
            "a late delta after it finished": ([*self.CALL, rest, done, {
                "type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '{"p": 1}'}, completed],
                [0, 1], "message_stop"),
        }
        for name, (after, closed, last) in cases.items():
            with self.subTest(name):
                def upstream(handler, body, after=after):
                    _sse_open(handler)
                    _sse_write(handler, {"type": "response.created"}, self.TEXT, *after)

                status, got, reset, _ = self.ask(upstream)
                self.assertEqual((status, reset), (200, None))
                events = _anthropic_events(got)
                self.assertEqual([data["index"] for event, data in events if event == "content_block_stop"], closed)
                self.assertEqual(events[-1][0], last)
                arguments = "".join(data["delta"]["partial_json"] for event, data in events
                                    if event == "content_block_delta" and data["index"] == 1)
                self.assertEqual(arguments, '{"path": "a.' if name == "cut" else '{"path": "a.py"}')
                if last == "message_stop":
                    self.assertEqual(events[-2][1]["delta"]["stop_reason"], "tool_use")

    def test_a_quiet_answer_gets_pings_and_ends_whole(self):
        def upstream(handler, body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"}, self.TEXT, *self.CALL)
            time.sleep(0.4)  # The rest of a tool call's arguments, or thinking without a summary: nothing to pass on.
            _sse_write(handler, {"type": "response.output_item.done", "item": {
                "type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "Write",
                "arguments": '{"path": "a.py"}'}},
                {"type": "response.completed", "response": {"status": "completed", "output": [], "usage": self.USAGE}})

        with mock.patch("covey.backends.gateway.bridges.KEEPALIVE_EVERY", 0.05):
            status, got, reset, logs = self.ask(upstream)
        self.assertEqual((status, reset), (200, None))
        call_closed = b'event: content_block_stop\ndata: {"type": "content_block_stop", "index": 1}'
        quiet = got[got.index(b'"partial_json": "{\\"path\\": \\"a."'):got.index(call_closed)]
        self.assertGreaterEqual(quiet.count(b'\n\nevent: ping\ndata: {"type": "ping"}\n\n'), 2, got)
        names = [name for name, _ in _anthropic_events(got)]
        self.assertEqual(names[-2:], ["message_delta", "message_stop"])
        self.assertEqual(_anthropic_events(got)[-2][1]["delta"]["stop_reason"], "tool_use")
        self.assertEqual(len(logs), 1, logs)
        self.assertRegex(logs[0], r"^anthropic_bridge stream stop=tool_use model=m1 effort=high ms=\d+ sent_text=3 "
                                  r"sent_calls=1 connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1$")
        self.assertEqual(_keepalive_threads("anthropic-keepalive"), [])  # Joined before the connection closed.

    def test_an_answer_the_upstream_broke_off_is_logged_masked_and_ends_on_an_api_error(self):
        broken = {"type": "response.failed", "response": {"error": {
            "code": "server_error", "message": "key Bearer sk-live-1234 of ops@example.com refused"}}}
        ends = {
            "reset": (reset_connection,
                      '{"code": "stream_dropped", "message": "upstream stream ended early (ConnectionResetError)"}'),
            "eof": (lambda handler: None, '{"code": "stream_dropped", "message": "upstream stream ended early"}'),
            "failed": (lambda handler: _sse_write(handler, broken),
                       '{"code": "server_error", "message": "key Bearer [已隐藏] of <email> refused"}'),
        }
        for name, (end, said) in ends.items():
            with self.subTest(name):
                def upstream(handler, body, end=end):
                    _sse_open(handler)
                    _sse_write(handler, {"type": "response.created"}, self.TEXT)
                    end(handler)

                status, got, reset, logs = self.ask(upstream)
                self.assertEqual((status, reset), (200, None))  # Claude Code, met with resets, waits past a minute.
                events = _anthropic_events(got)
                self.assertEqual([n for n, _ in events][-2:], ["content_block_stop", "error"])
                self.assertEqual(events[-1][1]["error"]["type"], "api_error")
                self.assertEqual(len(logs), 1, logs)
                self.assertRegex(logs[0], r"^anthropic_bridge stream_failed model=m1 effort=high ms=\d+ sent_text=3 "
                                          r"sent_calls=0 connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1 end=api_error error=")
                self.assertEqual(logs[0].split(" error=", 1)[1], said)
                self.assertNotIn("sk-live", logs[0])
                self.assertEqual(_keepalive_threads("anthropic-keepalive"), [])

    def test_a_client_that_hangs_up_is_logged_and_its_keepalive_stops(self):
        hung_up = threading.Event()

        def upstream(handler, body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"}, self.TEXT)
            hung_up.wait(5)
            time.sleep(0.3)  # A keepalive meets the hang-up first: the words written after it are never counted.
            try:
                for _ in range(40):
                    time.sleep(0.05)
                    _sse_write(handler, {"type": "response.output_text.delta", "delta": "lo"})
            except OSError:
                return  # The bridge stopped reading once its client was gone.

        with mock.patch("covey.backends.gateway.bridges.KEEPALIVE_EVERY", 0.05):
            logs = []
            gone = threading.Event()

            def log(line):
                logs.append(line)
                if "client_gone" in line:
                    gone.set()

            with LoopbackServer(upstream, "anth-up", read_body=read_http_body, verbs=("POST",)) as up:
                bridge = AnthropicResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                                  [ModelSpec("m1", "M1")], default_model="m1", log=log)
                with LoopbackServer(bridge.handle, "anth-bridge", read_body=read_http_body, verbs=("POST",)) as srv:
                    status, got, _ = _stream_post(srv.base_url, "/v1/messages", ANTH_ASK, hang_up_after=b'"Hel"')
                    hung_up.set()
                    self.assertTrue(gone.wait(5), logs)
                    deadline = time.monotonic() + 5
                    while _keepalive_threads("anthropic-keepalive") and time.monotonic() < deadline:
                        time.sleep(0.01)
        self.assertEqual(status, 200)
        self.assertEqual(len(logs), 1, logs)
        self.assertTrue(re.match(r"^anthropic_bridge client_gone model=m1 effort=high ms=\d+ sent_text=3 sent_calls=0 "
                                 r"connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1 "
                                 r"error=(BrokenPipeError|ConnectionResetError)$", logs[0]), logs)
        self.assertEqual(_keepalive_threads("anthropic-keepalive"), [])

    def test_stage_timings_record_first_connect_ms_and_distinguish_silent_vs_streaming_disconnect(self):
        """Per-call bridge logs connect_ms on the first request (and '-' on subsequent requests) plus open/first_ev/
        first_text/streaming metadata without ever logging reply content."""
        secret = "SECRET_POLISH_TEXT_NEVER_LOGGED"
        # 1) First request on bridge gets numeric connect_ms; second request gets '-'.
        def ok_up(handler, _body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"},
                       {"type": "response.output_text.delta", "delta": secret},
                       {"type": "response.completed", "response": {"status": "completed", "output": [], "usage": {}}})

        logs: list[str] = []
        with LoopbackServer(ok_up, "anth-timing-up", read_body=read_http_body, verbs=("POST",)) as up:
            bridge = AnthropicResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                              [ModelSpec("m1", "M1")], default_model="m1", log=logs.append)
            with LoopbackServer(bridge.handle, "anth-timing-br", read_body=read_http_body, verbs=("POST",)) as srv:
                time.sleep(0.02)
                _stream_post(srv.base_url, "/v1/messages", ANTH_ASK)
                _stream_post(srv.base_url, "/v1/messages", ANTH_ASK)
        self.assertEqual(len(logs), 2, logs)
        self.assertRegex(logs[0], r"connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1$")
        self.assertRegex(logs[1], r"connect_ms=- open_ms=\d+ first_ev_ms=\d+ first_text_ms=\d+ last_text_gap_ms=\d+ streaming=1$")
        self.assertNotIn(secret, "\n".join(logs))

        # 2) Client disconnects before any text delta (thinking only): first_text_ms='-', streaming=0.
        hung_up = threading.Event()
        gone = threading.Event()
        silent_logs: list[str] = []

        def silent_up(handler, _body):
            _sse_open(handler)
            _sse_write(handler, {"type": "response.created"},
                       {"type": "response.reasoning_summary_text.delta", "delta": "thinking"})
            hung_up.wait(5)
            time.sleep(0.2)
            try:
                for _ in range(30):
                    time.sleep(0.04)
                    _sse_write(handler, {"type": "response.reasoning_summary_text.delta", "delta": "."})
            except OSError:
                return

        def capture(line: str) -> None:
            silent_logs.append(line)
            if "client_gone" in line:
                gone.set()

        with mock.patch("covey.backends.gateway.bridges.KEEPALIVE_EVERY", 0.05):
            with LoopbackServer(silent_up, "anth-silent-up", read_body=read_http_body, verbs=("POST",)) as up:
                bridge = AnthropicResponsesBridge(ResponsesUpstream(up.base_url, responses_path="/responses"),
                                                  [ModelSpec("m1", "M1")], default_model="m1", log=capture)
                with LoopbackServer(bridge.handle, "anth-silent-br", read_body=read_http_body, verbs=("POST",)) as srv:
                    _stream_post(srv.base_url, "/v1/messages", ANTH_ASK, hang_up_after=b'"thinking_delta"')
                    hung_up.set()
                    self.assertTrue(gone.wait(5), silent_logs)
        self.assertRegex(silent_logs[0], r"sent_text=0 sent_calls=0 connect_ms=\d+ open_ms=\d+ first_ev_ms=\d+ first_text_ms=- last_text_gap_ms=- streaming=0 error=")
        self.assertEqual(_keepalive_threads("anthropic-keepalive"), [])


class FourHarnessUnifiedGatewayTests(unittest.TestCase):
    def tearDown(self):
        gateways.configure(None)
        gateways.forget()

    def test_codex_relay_lazy_models_path_and_upstream_id_rewrite(self):
        seen: list[tuple[str, dict, dict]] = []

        def fake_up(handler, body):
            if handler.path == "/models":
                _send_bytes(handler, 200, "application/json", json.dumps({
                    "models": [{"id": "gpt-6-pub", "display_name": "GPT 6 Pub", "upstream_id": "raw-gpt-6"}],
                }).encode("utf-8"))
                return
            seen.append((handler.path, dict(handler.headers.items()), json.loads(body.decode("utf-8"))))
            _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="ok"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-codex", read_body=read_http_body, verbs=("GET", "POST")) as up:
            key_file = Path(td) / "lazy.key"
            key_file.write_text("real-codex-secret\n", encoding="utf-8")
            os.chmod(key_file, 0o600)
            gateways.configure({"lz": {
                "display": "LazyGW", "prefix": "lz/", "base_url": up.base_url,
                "key_file": str(key_file), "auth_mode": "relay_lazy",
                "protocols": ["openai-responses"], "models_path": "/models", "protocol_mode": "default",
            }})
            gw = gateways.named("lz")
            ctx = _ctx(Path(td), model="lz/gpt-6-pub", effort="high", backend_cmd=["codex"])
            catalog = codex_gateway.refresh(ctx, {})
            self.assertIn("lz/gpt-6-pub", catalog)

            with gateway_relay(None, gw, ctx.state_dir, "codex", model="gpt-6-pub", effort="high") as (relay, _specs):
                bound_ctx, bound_env = codex_gateway.bind(ctx, gw, {}, relay.base_url)
                self.assertEqual(bound_ctx.model, "gpt-6-pub")
                # models_path='/models' -> no extra '/v1' suffix; child env never receives real secret.
                self.assertEqual(bound_ctx.options["thread_config"]["model_providers.lz.base_url"], relay.base_url)
                self.assertEqual(bound_env["COVEY_GATEWAY_RELAY_KEY"], PLACEHOLDER_KEY)
                self.assertNotIn("real-codex-secret", json.dumps(bound_env))
                # Request through relay injects real secret lazily and rewrites model id to raw-gpt-6.
                status, _, _ = _http_call(relay.base_url + "/responses", "POST", {"model": "gpt-6-pub", "input": []},
                                          headers={"Authorization": "Bearer " + PLACEHOLDER_KEY})
                self.assertEqual(status, 200)
                self.assertEqual(seen[0][0], "/responses")
                self.assertEqual(seen[0][1].get("Authorization"), "Bearer real-codex-secret")
                self.assertEqual(seen[0][2]["model"], "raw-gpt-6")

    def test_claude_bridged_gateway_catalog_fallback_turn_and_availability(self):
        seen_paths: list[str] = []

        def fake_up(handler, body):
            seen_paths.append(handler.path)
            if handler.path == "/v1/models":
                _send_bytes(handler, 200, "application/json", json.dumps({
                    "data": [{"id": "gpt-6-cc", "protocol": "openai-responses", "display_name": "gpt-6-cc"}],
                }).encode("utf-8"))
                return
            _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="from responses"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-cc", read_body=read_http_body, verbs=("GET", "POST")) as up:
            gateways.configure({"ccgw": {
                "display": "CCGW", "prefix": "ccgw/", "base_url": up.base_url,
                "key_env": "CCGW_KEY", "protocols": ["openai-responses"], "allow_bridge": True,
            }})
            ctx = _ctx(Path(td), model="ccgw/gpt-6-cc", effort="high", backend_cmd=["claude"])
            backend = claude_bridge.ClaudeBackend()
            with mock.patch.dict(os.environ, {"CCGW_KEY": "cc-secret"}, clear=False):
                # Even when native claude CLI probe fails (gateway-only user), catalog falls back to unified gateway models.
                with mock.patch.object(claude_bridge, "model_catalog", side_effect=RuntimeError("not logged in")):
                    rows = backend.refresh_model_catalog(ctx)
                self.assertIn("ccgw/gpt-6-cc", rows)
                self.assertEqual(launch_models.claude_names(rows)["ccgw/gpt-6-cc"]["display_name"], "GPT-6 Cc")

                # Availability passes when claude auth status says loggedIn=False but a claude gateway is ready.
                fake_proc = SimpleNamespace(stdout=json.dumps({"loggedIn": False}))
                with mock.patch.object(availability.shutil, "which", return_value="/usr/bin/claude"), \
                        mock.patch.object(availability.subprocess, "run", return_value=fake_proc):
                    availability._logins.clear()
                    checked = availability.local_check("claude", ctx)
                    self.assertEqual(checked["status"], "configured")
                    self.assertIn("gateway ready", checked["scope"])
                    self.assertIsNone(availability.check_or_raise("claude", ctx))  # Its gateway's model: no sign-in.

                # Turn wiring strips prefix, starts bridge, preserves Auto Memory, and serves Anthropic requests.
                with claude_bridge._extension_turn(ctx, {"PATH": "/usr/bin"}) as (turn_ctx, turn_env):
                    self.assertEqual(turn_ctx.model, "gpt-6-cc")
                    self.assertEqual(turn_ctx.options["subagent_model"], "gpt-6-cc")
                    self.assertTrue(turn_ctx.options["claude_provider_handled"])
                    self.assertEqual(turn_env["ANTHROPIC_AUTH_TOKEN"], PLACEHOLDER_KEY)
                    self.assertEqual(turn_env["ANTHROPIC_API_KEY"], "")
                    self.assertEqual(turn_env[claude_bridge.GATEWAY_MODELS_ENV], "0")
                    self.assertIn("127.0.0.1", turn_env["NO_PROXY"])
                    self.assertEqual(claude_upstream.settings(turn_ctx), {})
                    self.assertNotIn(claude_argv.NO_AUTO_MEMORY, claude_argv.turn_env(turn_ctx, turn_env))

                    status, raw, _ = _http_call(
                        turn_env["ANTHROPIC_BASE_URL"] + "/v1/messages", "POST",
                        {"model": "gpt-6-cc", "stream": False, "messages": [{"role": "user", "content": "hello"}]},
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw)["content"][1]["text"], "from responses")
                    self.assertIn("/v1/responses", seen_paths)

            # Without a ready gateway key, loggedIn=False still marks claude unavailable.
            with mock.patch.dict(os.environ, {"CCGW_KEY": ""}, clear=False), \
                    mock.patch.object(availability.shutil, "which", return_value="/usr/bin/claude"), \
                    mock.patch.object(availability.subprocess, "run", return_value=SimpleNamespace(stdout='{"loggedIn":false}')):
                availability._logins.clear()
                self.assertEqual(availability.local_check("claude", ctx)["status"], "unavailable")

    def test_agy_bridged_gateway_catalog_turn_and_512k_compact_override(self):
        def fake_up(handler, body):
            if handler.path == "/models":
                _send_bytes(handler, 200, "application/json", json.dumps({
                    "data": [{"id": "gemini-4-pro", "max_tokens": 1048576, "max_output_tokens": 65536}],
                }).encode("utf-8"))
                return
            _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="agy bridged"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-agy", read_body=read_http_body, verbs=("GET", "POST")) as up:
            gateways.configure({"agw": {
                "display": "AGW", "prefix": "agw/", "base_url": up.base_url,
                "key_env": "AGW_KEY", "protocols": ["openai-responses"],
                "models_path": "/models", "protocol_mode": "default", "allow_bridge": True,
            }})
            ctx = _ctx(Path(td), model="agw/gemini-4-pro", effort="high", backend_cmd=["agy"])
            backend = agy_bridge.AntigravityBackend()
            with mock.patch.dict(os.environ, {"AGW_KEY": "agy-secret"}, clear=False):
                # Falls back to gateway models when `agy models` fails (no Google OAuth).
                fake_done = SimpleNamespace(returncode=1, stdout="", stderr="not signed in")
                with mock.patch.object(agy_bridge.subprocess, "run", return_value=fake_done):
                    rows = backend.refresh_model_catalog(ctx)
                self.assertIn("agw/gemini-4-pro", rows)
                self.assertEqual(launch_models.agy_names(rows)["agw/gemini-4-pro"]["display_name"], "Gemini 4 Pro")

                base_env = {
                    "AGY_LLM_GATEWAY_HEADERS": "stale", "GEMINI_API_KEY": "stale",
                    "GOOGLE_GEMINI_BASE_URL": "https://stale.example",
                }
                with agy_bridge._turn_context(ctx, base_env) as (turn_ctx, turn_env, switch):
                    self.assertIsNone(switch)
                    self.assertEqual(turn_ctx.model, "gemini-4-pro")
                    self.assertEqual(turn_env["AGY_LLM_GATEWAY_WIRE_PROTOCOL"], "genai")
                    self.assertEqual(turn_env["AGY_LLM_GATEWAY_API_KEY"], PLACEHOLDER_KEY)
                    self.assertEqual(turn_env["AGY_CLI_AUTO_COMPACT_OVERRIDE"], "512K")
                    self.assertNotIn("AGY_LLM_GATEWAY_HEADERS", turn_env)
                    self.assertNotIn("GEMINI_API_KEY", turn_env)
                    self.assertIn("127.0.0.1", turn_env["NO_PROXY"])

                    status, raw, _ = _http_call(
                        turn_env["AGY_LLM_GATEWAY_URL"] + "/v1beta/models/gemini-4-pro:generateContent", "POST",
                        {"contents": [{"role": "user", "parts": [{"text": "hello"}]}]},
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw)["candidates"][0]["content"]["parts"][1]["text"], "agy bridged")

    def test_dsh_bridged_responses_gateway_and_adapter_availability(self):
        mod_name = "tests._fake_dsh_adapter_unit"
        fake_mod = types.ModuleType(mod_name)
        fake_mod.ensure_ready = lambda gw, env=None: {"action": "ok"}
        fake_mod.is_ready = lambda gw, env=None: True
        fake_mod.token_loader = lambda gw, env=None: (lambda: "dsh-adapter-tok")
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)

        def fake_up(handler, body):
            if handler.path == "/models":
                _send_bytes(handler, 200, "application/json", json.dumps([
                    {"id": "ds-resp", "display_name": "DeepSeek Resp"},
                ]).encode("utf-8"))
                return
            _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="dsh bridged"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-dsh", read_body=read_http_body, verbs=("GET", "POST")) as up:
            # Make this gateway the only dsh gateway by patching gateways.all_gateways directly.
            gw = gateways.parse("dshresp", {
                "display": "DshResp", "prefix": "", "base_url": up.base_url,
                "harnesses": ["dsh"], "protocols": ["openai-responses"], "allow_bridge": True,
                "models_path": "/models", "protocol_mode": "default", "auth_mode": "relay_lazy", "adapter": mod_name,
            }, "")
            ctx = _ctx(Path(td), model="ds-resp", effort="high", backend_cmd=["dsh"])
            backend = dsh_bridge.DshBackend()

            with mock.patch.object(gateways, "all_gateways", return_value=(gw,)):
                with mock.patch.object(availability.shutil, "which", return_value="/usr/bin/dsh"):
                    self.assertEqual(availability.local_check("dsh", ctx)["status"], "configured")
                catalog = backend.refresh_model_catalog(ctx)
                self.assertIn("ds-resp", catalog)

                captured = {}

                def fake_headless(request, argv, env):
                    patch_path = argv[argv.index("--patch") + 1]
                    captured["patch"] = json.loads(Path(patch_path).read_text(encoding="utf-8"))
                    captured["env"] = dict(env)
                    # Exercise the live loopback bridge started by DshBackend.run().
                    base_url = captured["patch"][0]["config"]["providers"]["dshresp"]["baseURL"]
                    status, raw, _ = _http_call(
                        base_url + "/v1/messages", "POST",
                        {"model": "ds-resp", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
                    )
                    captured["status"] = status
                    captured["reply"] = json.loads(raw)["content"][1]["text"]
                    return SimpleNamespace(status="completed", text="ok")

                with mock.patch.object(dsh_bridge, "run_headless", side_effect=fake_headless):
                    backend.run(RunRequest(ctx, "hello"))

                self.assertEqual(captured["status"], 200)
                self.assertEqual(captured["reply"], "dsh bridged")
                self.assertEqual(captured["env"]["COVEY_GATEWAY_RELAY_KEY"], PLACEHOLDER_KEY)
                self.assertIn("127.0.0.1", captured["env"]["NO_PROXY"])
                self.assertTrue(captured["patch"][0]["config"]["providers"]["dshresp"]["baseURL"].startswith("http://127.0.0.1:"))


class ConnectionDiscoveryTests(unittest.TestCase):
    def test_fetch_models_empty_path_adapter_discover_and_protocol_mode_default(self):
        mod_name = "tests._fake_conn_adapter_unit"
        ensured = []
        fake_mod = types.ModuleType(mod_name)
        fake_mod.ensure_ready = lambda gw, env=None: ensured.append(gw.name)
        fake_mod.discover_models = lambda gw, env=None, timeout=20: [
            {"id": "m-plain", "display_name": "Plain Model", "upstream_id": "raw-plain"},
            {"id": "m-anth", "protocol": "anthropic", "efforts": ["low", "high"], "default_effort": "high"},
        ]
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)

        gw = gateways.parse("connadp", {
            "display": "ConnAdp", "prefix": "ca/", "base_url": "http://127.0.0.1:9",
            "protocols": ["openai-responses", "anthropic-messages"], "protocol_mode": "default",
            "auth_mode": "relay_lazy", "adapter": mod_name,
        }, "")
        with tempfile.TemporaryDirectory() as td:
            resp_cat = connection.catalog_for_harness(gw, Path(td), "codex", refresh=True)
            self.assertEqual(ensured, ["connadp"])
            self.assertIn("m-plain", resp_cat)
            self.assertNotIn("m-anth", resp_cat)
            self.assertEqual(connection.resolve_upstream_model(gw, "m-plain", state_dir=Path(td)), "raw-plain")
            # protocol_mode='default' allows effort on models that omit supported_reasoning_levels.
            connection.check_model(gw, Path(td), connection.RESPONSES, "m-plain", "high")
            # Anthropic harness sees both default row and explicit anthropic row.
            anth_cat = connection.catalog_for_harness(gw, Path(td), "claude", refresh=False)
            self.assertEqual(sorted(anth_cat), ["m-anth", "m-plain"])

        # Empty models_path returns [] without any HTTP fetch.
        gw_empty = gateways.parse("nomodels", {
            "display": "NoModels", "prefix": "nm/", "base_url": "http://127.0.0.1:9",
            "key_env": "NM_KEY", "models_path": "",
        }, "")
        self.assertEqual(connection.fetch_models(gw_empty), [])

    def test_adapter_base_url_routes_the_directory_and_turns(self):
        """An address only the adapter knows (a per-machine route under the port's root) reaches every upstream call."""
        seen: list[tuple[str, str]] = []

        def fake_up(handler, body):
            seen.append((handler.command, handler.path))
            if handler.path == "/route/r1/api/models":
                _send_bytes(handler, 200, "application/json", json.dumps({
                    "models": [{"id": "gpt-6-pub", "display_name": "GPT 6 Pub"}],
                }).encode("utf-8"))
            elif handler.path == "/route/r1/api/responses":
                _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="ok"))
            else:
                _send_bytes(handler, 404, "application/json", b"{}")

        mod_name = "tests._fake_route_adapter_unit"
        asked: list[tuple[object, str]] = []
        fake_mod = types.ModuleType(mod_name)
        fake_mod.token_loader = lambda gw, env=None: (lambda: "route-tok")
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-route", read_body=read_http_body, verbs=("GET", "POST")) as up:
            def base_url(gw, env, protocol):
                asked.append((env, protocol))
                return up.base_url + "/route/r1/api/"

            fake_mod.base_url = base_url
            gw = gateways.parse("routed", {
                "display": "Routed", "prefix": "rt/", "base_url": up.base_url,
                "protocols": ["openai-responses"], "models_path": "/models", "protocol_mode": "default",
                "auth_mode": "relay_lazy", "adapter": mod_name,
            }, "")
            self.assertIn("gpt-6-pub", connection.catalog_for_harness(gw, Path(td), "codex", refresh=True))
            with gateway_relay(None, gw, Path(td), "codex", model="gpt-6-pub", effort="high",
                               env={"X": "1"}) as (relay, _specs):
                status, _, _ = _http_call(relay.base_url + "/responses", "POST", {"model": "gpt-6-pub", "input": []})
            self.assertEqual(status, 200)
            with gateway_relay(None, gw, Path(td), "claude", model="gpt-6-pub", effort="high") as (server, _specs):
                status, _, _ = _http_call(server.base_url + "/v1/messages", "POST", {
                    "model": "gpt-6-pub", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(status, 200)
        self.assertEqual(seen, [("GET", "/route/r1/api/models"), ("POST", "/route/r1/api/responses"),
                                ("POST", "/route/r1/api/responses")])
        # The hook gets the canonical protocol name and the turn's environment.
        self.assertEqual({proto for _env, proto in asked}, {connection.RESPONSES})
        self.assertIn(({"X": "1"}, connection.RESPONSES), asked)

    def test_upstream_url_keeps_the_override_and_the_declared_address(self):
        mod_name = "tests._fake_url_adapter_unit"
        fake_mod = types.ModuleType(mod_name)
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)
        gw = gateways.parse("urlgw", {
            "display": "UrlGW", "prefix": "ug/", "base_url": "http://127.0.0.1:9/root/",
            "base_url_env": "UNIT_URLGW_BASE_URL", "auth_mode": "relay_lazy", "adapter": mod_name,
            "protocols": {"anthropic-messages": "http://127.0.0.1:9/messages", "openai-responses": ""},
        }, "")
        with mock.patch.dict(os.environ, {"UNIT_URLGW_BASE_URL": ""}):
            # No hook: the declared per-protocol endpoint, else base_url.
            self.assertEqual(gateways.upstream_url(gw, "anthropic"), "http://127.0.0.1:9/messages")
            self.assertEqual(gateways.upstream_url(gw, connection.RESPONSES), "http://127.0.0.1:9/root")
            fake_mod.base_url = lambda gw, env, protocol: "" if protocol == connection.MESSAGES else "http://127.0.0.1:9/r/"
            self.assertEqual(gateways.upstream_url(gw, "anthropic"), "http://127.0.0.1:9/messages")
            self.assertEqual(gateways.upstream_url(gw, connection.RESPONSES), "http://127.0.0.1:9/r")
            fake_mod.base_url = lambda gw, env, protocol: None
            with self.assertRaisesRegex(ValueError, "适配器给出的地址无效"):
                gateways.upstream_url(gw, connection.RESPONSES)
        # A deployment's override wins and the hook is not asked.
        fake_mod.base_url = mock.Mock(side_effect=AssertionError("asked"))
        with mock.patch.dict(os.environ, {"UNIT_URLGW_BASE_URL": "http://127.0.0.1:9/pinned/"}):
            self.assertEqual(gateways.upstream_url(gw, connection.RESPONSES), "http://127.0.0.1:9/pinned")
        fake_mod.base_url.assert_not_called()

    def test_an_orchestration_mode_reaches_the_upstream_as_xhigh_not_max(self):
        from covey.backends.gateway.bridges import anthropic_to_responses_payload, normalize_effort

        for mode in ("ultra", "ultracode", "UltraCode"):
            with self.subTest(mode=mode):
                self.assertEqual(normalize_effort(mode), "xhigh")
                _payload, effort = anthropic_to_responses_payload(
                    {"model": "m", "messages": [{"role": "user", "content": "hi"}]}, default_effort=mode)
                self.assertEqual(effort, "xhigh")

    def test_none_and_minimal_efforts_across_bridges_claude_agy_and_codex(self):
        from covey.backends.codex import appserver as codex_appserver
        from covey.backends.gateway.bridges import (
            anthropic_to_responses_payload,
            gemini_to_responses_payload,
            normalize_effort,
            split_model_effort,
        )

        # Pure effort normalization & suffix splitting preserve none and minimal.
        self.assertEqual(normalize_effort("none"), "none")
        self.assertEqual(normalize_effort("minimal"), "minimal")
        self.assertEqual(split_model_effort("demo-model-none"), ("demo-model", "none"))
        self.assertEqual(split_model_effort("demo-model-minimal"), ("demo-model", "minimal"))

        # Gemini -> Responses payload mapping.
        p0, e0 = gemini_to_responses_payload(
            {"contents": [], "generationConfig": {"thinkingConfig": {"thinkingBudget": 0}}},
            "demo", default_effort="high",
        )
        self.assertEqual((e0, p0["reasoning"]), ("none", {"effort": "none"}))
        p_min, e_min = gemini_to_responses_payload(
            {"contents": [], "generationConfig": {"thinkingConfig": {"thinkingLevel": "MINIMAL"}}},
            "demo", default_effort="high",
        )
        self.assertEqual((e_min, p_min["reasoning"]), ("minimal", {"effort": "minimal", "summary": "auto"}))
        p_forced, e_forced = gemini_to_responses_payload(
            {"contents": [], "generationConfig": {"thinkingConfig": {"thinkingLevel": "HIGH"}}},
            "demo", default_effort="minimal", force_effort=True,
        )
        self.assertEqual((e_forced, p_forced["reasoning"]), ("minimal", {"effort": "minimal", "summary": "auto"}))

        # Anthropic -> Responses payload mapping.
        a_off, ae_off = anthropic_to_responses_payload(
            {"model": "demo", "thinking": {"type": "disabled"}, "messages": []}, default_effort="high",
        )
        self.assertEqual((ae_off, a_off["reasoning"]), ("none", {"effort": "none"}))
        a_forced, ae_forced = anthropic_to_responses_payload(
            {"model": "demo", "output_config": {"effort": "high"}, "thinking": {"type": "enabled", "budget_tokens": 12000}, "messages": []},
            default_effort="none", force_effort=True,
        )
        self.assertEqual((ae_forced, a_forced["reasoning"]), ("none", {"effort": "none"}))

        # End-to-end Claude, Agy, Codex and direct Anthropic PassthroughRelay.
        seen_bodies: list[dict] = []

        def fake_up(handler, body):
            if handler.path == "/v1/models":
                _send_bytes(handler, 200, "application/json", json.dumps({
                    "data": [{
                        "id": "m-think",
                        "display_name": "M Think",
                        "context_length": 1000000,
                        "supported_reasoning_levels": [{"effort": "none"}, {"effort": "minimal"}, {"effort": "high"}],
                        "default_reasoning_level": "high",
                    }],
                }).encode("utf-8"))
                return
            seen_bodies.append(json.loads((body or b"{}").decode("utf-8")))
            if handler.path == "/v1/messages":
                _send_bytes(handler, 200, "application/json", json.dumps({"id": "msg_1", "content": []}).encode("utf-8"))
            else:
                _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="ok"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-none", read_body=read_http_body, verbs=("GET", "POST")) as up, \
                mock.patch.dict(os.environ, {"THGW_KEY": "th-secret"}, clear=False):
            gateways.configure({
                "thgw": {
                    "display": "THGW", "prefix": "thgw/", "base_url": up.base_url,
                    "key_env": "THGW_KEY", "protocols": ["openai-responses"],
                    "protocol_mode": "default", "allow_bridge": True,
                },
                "thdir": {
                    "display": "THDir", "prefix": "thdir/", "base_url": up.base_url,
                    "key_env": "THGW_KEY", "protocols": ["anthropic-messages"],
                    "protocol_mode": "default", "allow_bridge": False,
                },
            })
            self.addCleanup(gateways.configure, None)

            # Claude: catalog keeps none/minimal; CLI argv omits --effort none/minimal while bridge forces reasoning.effort.
            cc_backend = claude_bridge.ClaudeBackend()
            cc_ctx = _ctx(Path(td), model="thgw/m-think", effort="none", backend_cmd=["claude"])
            with mock.patch.object(claude_bridge, "model_catalog", side_effect=RuntimeError("no login")):
                cc_rows = cc_backend.refresh_model_catalog(cc_ctx)
            self.assertEqual([r["effort"] for r in cc_rows["thgw/m-think"]["supported_reasoning_levels"]],
                             ["none", "minimal", "high"])
            for eff in ("none", "minimal"):
                turn_in = _ctx(Path(td), model="thgw/m-think", effort=eff, backend_cmd=["claude"])
                with claude_bridge._extension_turn(turn_in, {"PATH": "/usr/bin"}) as (turn_ctx, turn_env):
                    argv = claude_argv.stream_argv(cc_backend, turn_ctx)
                    self.assertNotIn("--effort", argv)
                    status, _, _ = _http_call(
                        turn_env["ANTHROPIC_BASE_URL"] + "/v1/messages", "POST",
                        {"model": "m-think", "stream": False, "output_config": {"effort": "high"},
                         "messages": [{"role": "user", "content": "hi"}]},
                    )
                    self.assertEqual(status, 200)
            self.assertEqual(seen_bodies[0]["reasoning"], {"effort": "none"})
            self.assertEqual(seen_bodies[1]["reasoning"], {"effort": "minimal", "summary": "auto"})

            # Direct Anthropic passthrough: Claude effort=none injects thinking.type=disabled and strips output_config.effort.
            dir_ctx = _ctx(Path(td), model="thdir/m-think", effort="none", backend_cmd=["claude"])
            with claude_bridge._extension_turn(dir_ctx, {"PATH": "/usr/bin"}) as (turn_ctx, turn_env):
                self.assertNotIn("--effort", claude_argv.stream_argv(cc_backend, turn_ctx))
                status, _, _ = _http_call(
                    turn_env["ANTHROPIC_BASE_URL"] + "/v1/messages", "POST",
                    {"model": "m-think", "output_config": {"effort": "high"}, "messages": [{"role": "user", "content": "hi"}]},
                )
                self.assertEqual(status, 200)
            self.assertEqual(seen_bodies[2]["thinking"], {"type": "disabled"})
            self.assertNotIn("output_config", seen_bodies[2])

            # Agy: catalog keeps none/minimal; --effort none passed, --effort minimal omitted & bridge-enforced.
            agy_be = agy_bridge.AntigravityBackend()
            agy_ctx_none = _ctx(Path(td), model="thgw/m-think", effort="none", backend_cmd=["agy"])
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="not signed in")):
                agy_rows = agy_be.refresh_model_catalog(agy_ctx_none)
            self.assertEqual([r["effort"] for r in agy_rows["thgw/m-think"]["supported_reasoning_levels"]],
                             ["none", "minimal", "high"])
            self.assertEqual(agy_be.normalize_model_settings(agy_ctx_none, "thgw/m-think", "none"), ("thgw/m-think", "none"))
            self.assertEqual(agy_be.normalize_model_settings(agy_ctx_none, "thgw/m-think", "minimal"), ("thgw/m-think", "minimal"))
            with agy_bridge._turn_context(agy_ctx_none, {}) as (tctx, tenv, _):
                self.assertIn("--effort", agy_be.argv(tctx, None, effort="none"))
                status, _, _ = _http_call(
                    tenv["AGY_LLM_GATEWAY_URL"] + "/v1beta/models/m-think:generateContent", "POST",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]},
                )
                self.assertEqual(status, 200)
            agy_ctx_min = _ctx(Path(td), model="thgw/m-think", effort="minimal", backend_cmd=["agy"])
            with agy_bridge._turn_context(agy_ctx_min, {}) as (tctx, tenv, _):
                self.assertNotIn("--effort", agy_be.argv(tctx, None, effort="minimal"))
                status, _, _ = _http_call(
                    tenv["AGY_LLM_GATEWAY_URL"] + "/v1beta/models/m-think:generateContent", "POST",
                    {"contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                     "generationConfig": {"thinkingConfig": {"thinkingLevel": "HIGH"}}},
                )
                self.assertEqual(status, 200)
            self.assertEqual(seen_bodies[3]["reasoning"], {"effort": "none"})
            self.assertEqual(seen_bodies[4]["reasoning"], {"effort": "minimal", "summary": "auto"})

            # Codex: check accepts none/minimal and thread_params forwards model_reasoning_effort verbatim.
            gw = gateways.named("thgw")
            for eff in ("none", "minimal"):
                cx_ctx = _ctx(Path(td), model="thgw/m-think", effort=eff, backend_cmd=["codex"])
                codex_gateway.check(cx_ctx, gw, {})
                params, _ = codex_appserver.thread_params(cx_ctx, "hi", None, "", {})
                self.assertEqual(params["config"]["model_reasoning_effort"], eff)


class ModelWithoutReasoningTests(unittest.TestCase):
    """A directory row whose level list is there and empty is an ordinary chat model: no levels on the launch card
    and no reasoning setting sent; a row with no list at all keeps the standard levels as before."""

    def tearDown(self):
        gateways.configure(None)
        gateways.forget()

    def test_an_empty_level_list_beats_the_gateways_levels_and_leaves_the_bridge_spec_without_any(self):
        from covey.backends.gateway.catalog import model_specs

        gw = gateways.parse("nr", {"display": "NR", "prefix": "nr/", "base_url": "https://nr.example.com",
                                   "key_env": "NR_KEY", "protocols": ["openai-responses"],
                                   "reasoning_levels": ["low", "high"]}, "")
        listed = connection.parse_catalog([
            {"id": "m-plain", "protocol": "openai-responses", "supported_reasoning_levels": []},
            {"id": "m-unlisted", "protocol": "openai-responses"},
            {"id": "m-unreadable", "protocol": "openai-responses", "supported_reasoning_levels": [{"x": 1}]},
        ], connection.RESPONSES, reasoning_levels=gw.reasoning_levels)
        self.assertEqual((listed["m-plain"]["supported_reasoning_levels"], listed["m-plain"].get("no_reasoning")), ([], True))
        for model in ("m-unlisted", "m-unreadable"):
            self.assertEqual([r["effort"] for r in listed[model]["supported_reasoning_levels"]], ["low", "high"], model)
            self.assertNotIn("no_reasoning", listed[model])
        specs = {spec.id: spec for spec in model_specs(gw, listed, default_effort="high")}
        self.assertEqual((specs["m-plain"].efforts, specs["m-plain"].default_effort), ((), ""))
        self.assertEqual((specs["m-unlisted"].efforts, specs["m-unlisted"].default_effort), (("low", "high"), "high"))

    def test_launch_menus_and_both_bridges_leave_a_model_without_reasoning_without_it(self):
        seen: list[dict] = []

        def fake_up(handler, body):
            if handler.path == "/v1/models":
                _send_bytes(handler, 200, "application/json", json.dumps({"data": [
                    {"id": "m-plain", "display_name": "M Plain", "supported_reasoning_levels": []},
                    {"id": "m-think", "display_name": "M Think"},
                ]}).encode("utf-8"))
                return
            seen.append(json.loads((body or b"{}").decode("utf-8")))
            _send_bytes(handler, 200, "text/event-stream", _sample_responses_sse(text="ok"))

        with tempfile.TemporaryDirectory() as td, \
                LoopbackServer(fake_up, "up-plain", read_body=read_http_body, verbs=("GET", "POST")) as up, \
                mock.patch.dict(os.environ, {"NRGW_KEY": "nr-secret"}, clear=False):
            gateways.configure({"nrgw": {
                "display": "NRGW", "prefix": "nrgw/", "base_url": up.base_url, "key_env": "NRGW_KEY",
                "protocols": ["openai-responses"], "protocol_mode": "default", "allow_bridge": True,
            }})
            cc_backend, agy_be = claude_bridge.ClaudeBackend(), agy_bridge.AntigravityBackend()
            cc_ctx = _ctx(Path(td), model="nrgw/m-plain", effort="", backend_cmd=["claude"])
            with mock.patch.object(claude_bridge, "model_catalog", side_effect=RuntimeError("no login")):
                cc_rows = cc_backend.refresh_model_catalog(cc_ctx)
            agy_ctx = _ctx(Path(td), model="nrgw/m-plain", effort="", backend_cmd=["agy"])
            with mock.patch.object(agy_bridge.subprocess, "run",
                                   return_value=SimpleNamespace(returncode=1, stdout="", stderr="not signed in")):
                agy_rows = agy_be.refresh_model_catalog(agy_ctx)
            for rows in (cc_rows, agy_rows):
                self.assertEqual(rows["nrgw/m-plain"]["supported_reasoning_levels"], [])
                self.assertIn("high", [r["effort"] for r in rows["nrgw/m-think"]["supported_reasoning_levels"]])

            asked = {"messages": [{"role": "user", "content": "hi"}], "stream": False,
                     "thinking": {"type": "enabled", "budget_tokens": 5000}}
            with claude_bridge._extension_turn(cc_ctx, {"PATH": "/usr/bin"}) as (_turn_ctx, turn_env):
                for model in ("m-plain", "m-think"):
                    status, _, _ = _http_call(turn_env["ANTHROPIC_BASE_URL"] + "/v1/messages", "POST",
                                              {**asked, "model": model})
                    self.assertEqual(status, 200)
            with agy_bridge._turn_context(agy_ctx, {}) as (_tctx, tenv, _):
                status, raw, _ = _http_call(tenv["AGY_LLM_GATEWAY_URL"] + "/v1beta/models")
                listing = {m["name"]: m["thinking"] for m in json.loads(raw)["models"]}
                self.assertEqual(listing["models/m-plain"], False)  # Once, under its own id.
                self.assertNotIn("models/m-plain-high", listing)
                self.assertTrue(listing["models/m-think-high"])
                status, _, _ = _http_call(tenv["AGY_LLM_GATEWAY_URL"] + "/v1beta/models/m-plain:generateContent", "POST",
                                          {"contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                                           "generationConfig": {"thinkingConfig": {"thinkingLevel": "HIGH"}}})
                self.assertEqual(status, 200)
        self.assertEqual([body["model"] for body in seen], ["m-plain", "m-think", "m-plain"])
        for body in (seen[0], seen[2]):  # An upstream refuses either on a model without reasoning.
            self.assertNotIn("reasoning", body)
            self.assertNotIn("include", body)
        self.assertEqual(seen[1]["reasoning"]["effort"], "medium")
        self.assertEqual(seen[1]["include"], ["reasoning.encrypted_content"])


if __name__ == "__main__":
    unittest.main()
