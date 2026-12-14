"""The relay makes Codex retry Acme's capacity 429s and otherwise passes traffic through unchanged."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from covey.backends.gateway.relay import (BOTH, DROPPED, GAVE_UP, GUARD_PENDING, LIMITED, OPENING_BYTES, REASON,
                                                  RECOVERED, RETRYING, Busy, BusyRelay, StreamGuard, blocked_response,
                                                  busy_detail, limit_wait, masked, stream_failure)
from covey.core.serving import LoopbackServer

SUB = {"thread-id": "child-thread-1", "x-openai-subagent": "collab_spawn"}  # A Codex sub-agent's request.

BUSY = json.dumps({"error": {"message": "业务申请资源不足，平台申请扩容", "code": "-2004"}}, ensure_ascii=False).encode()
SSE = {"Content-Type": "text/event-stream"}
CREATED = b'event: response.created\ndata: {"type":"response.created","response":{"id":"resp_1","error":null}}\n\n'
# What a turn on gpt-6.1-sol (of a Harness since retired) got on 2026-11-04 00:49: a 200 stream whose first event past the opening is an error.
THROUGHPUT = CREATED + (b'data: {"error":{"code":"429","message":"Requests have exceeded the throughput limit on your '
                        b'Provisioned-Managed deployment. If you continue to exceed your limit, consider increasing the '
                        b'number of provisioned throughput units deployed."}}\n\n')
ANSWER = (CREATED + b'event: response.in_progress\ndata: {"type":"response.in_progress"}\n\n'
          b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"ok"}\n\n'
          b'event: response.completed\ndata: {"type":"response.completed"}\n\n')
# A Gemini model behind a gateway refusing the content: a 500 whose error says so, or the same in a stream's error event.
PROHIBITED = "Request blocked due to prohibited content guidelines"
BLOCKED_500 = json.dumps({"error": {"code": 500, "message": PROHIBITED, "status": "INTERNAL"}}).encode()
BLOCKED_EVENT = (b'event: response.failed\ndata: {"type":"response.failed","response":{"error":'
                 b'{"code":"PROHIBITED_CONTENT","message":"' + PROHIBITED.encode() + b'"}}}\n\n')
NO_WAIT = mock.patch("covey.backends.gateway.relay.FIRST_BYTE_WAITS", (0.0, 0.0))


def relay_for(*args, **kwargs):
    return BusyRelay(*args, name="acme", display="Acme", **kwargs)


class Upstream:
    """Answers each POST with the next scripted reply, then with `then`, after `latency` seconds; records
    what it received."""
    def __init__(self, replies, then=None, latency=0):
        self.replies, self.then, self.latency, self.seen = list(replies), then, latency, []
        # A POST's redirect, if followed, comes as a GET.
        self.server = LoopbackServer(self.handle, None).__enter__()

    def handle(self, handler, body):
        self.seen.append((handler.path, handler.headers, body or b""))
        time.sleep(self.latency)
        status, headers, payload = self.replies.pop(0) if self.replies else self.then
        handler.send_response(status)
        for key, value in headers.items():
            handler.send_header(key, value)
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    @property
    def url(self):
        return self.server.base_url

    def close(self):
        self.server.__exit__()


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # The client sees a redirect the relay passed back.


def post(url, body=b'{"model":"m"}', timeout=10, headers=None):
    request = urllib.request.Request(url + "/v1/responses", data=body, method="POST", headers={
        "Authorization": "Bearer sk-unit", "x-source": "bridge-tests", "Content-Type": "application/json",
        "Connection": "keep-alive", "thread-id": "main-thread", **(headers or {})})
    try:
        with urllib.request.build_opener(Stay).open(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


class RelayTests(unittest.TestCase):
    def upstream(self, replies, then=None, latency=0):
        upstream = Upstream(replies, then, latency)
        self.addCleanup(upstream.close)
        return upstream

    def test_capacity_429s_are_held_and_sent_again_at_once_until_an_answer_comes(self):
        ok = (200, {"Content-Type": "text/event-stream"}, ANSWER)
        upstream = self.upstream([(429, {}, BUSY)] * 3 + [ok])
        notes, logs = [], []
        started = time.monotonic()
        with relay_for(upstream.url, notify=notes.append, log=logs.append) as relay:
            status, headers, body = post(relay.base_url)
        self.assertLess(time.monotonic() - started, 1.5)  # No backoff between the tries.
        self.assertEqual((status, body), (200, ANSWER))  # Codex never saw the 429s.
        self.assertEqual(headers["Content-Type"], "text/event-stream")
        self.assertEqual(notes, [])  # A burst shorter than SHOW_AFTER is only counted; the card never hears of it.
        self.assertEqual(len(upstream.seen), 4)
        for path, sent, data in upstream.seen:  # The same request each time, the SK and source passed through.
            self.assertEqual((path, data), ("/v1/responses", b'{"model":"m"}'))
            self.assertEqual((sent["Authorization"], sent["x-source"]), ("Bearer sk-unit", "bridge-tests"))
            self.assertNotEqual(sent.get("Connection"), "keep-alive")  # Hop-by-hop stays on its own hop.
        self.assertTrue(logs[0].startswith("acme busy began code=-2004 message=业务申请资源不足"), logs)
        self.assertRegex(logs[1], r"^acme busy ended status=200 retries=3 limited=0 seconds=\d+$")
        self.assertNotIn("sk-unit", "".join(logs))

    def test_a_long_run_reaches_the_card_after_show_after_then_every_note_interval(self):
        upstream = self.upstream([], then=(429, {}, BUSY), latency=0.02)
        notes = []
        with relay_for(upstream.url, window=0.7, note_every=0.2, show_after=0.2, notify=notes.append) as relay:
            self.assertEqual(post(relay.base_url)[0], 429)
        self.assertGreater(len(upstream.seen), 10)  # Tried again as soon as each 429 came back.
        *retrying, last = notes
        self.assertIn(len(retrying), range(2, 5))  # From 0.2 s, about every 0.2 s of the 0.7 s window.
        self.assertEqual({(note.state, note.child, note.runs) for note in retrying}, {(RETRYING, "", 1)})
        self.assertGreaterEqual(retrying[0].seconds, 0.2)
        self.assertGreater(retrying[0].retries, 1)  # The tries before SHOW_AFTER count.
        self.assertEqual([note.retries for note in retrying], sorted({note.retries for note in retrying}))
        # Given up: every 429 but the last was sent again.
        self.assertEqual((last.state, last.retries, last.total_retries), (GAVE_UP, len(upstream.seen) - 1,
                                                                           len(upstream.seen) - 1))
        self.assertGreater(last.seconds, 0.7)

    def test_runs_are_kept_per_thread_and_the_turns_totals_add_up(self):
        ok = (200, {}, b"data: x\n\n")
        upstream = self.upstream([(429, {}, BUSY)] * 2 + [ok] + [(429, {}, BUSY)] * 3 + [ok], latency=0.02)
        notes, logs = [], []
        with relay_for(upstream.url, show_after=0, notify=notes.append, log=logs.append) as relay:
            post(relay.base_url)
            post(relay.base_url, headers=SUB)
        main, child = [n for n in notes if n.state == RECOVERED]
        self.assertEqual((main.child, main.retries, main.runs, main.total_retries), ("", 2, 1, 2))
        # The sub-agent's wait is its own, told by its thread-id and x-openai-subagent headers.
        self.assertEqual((child.child, child.retries, child.runs, child.total_retries), ("child-thread-1", 3, 1, 3))
        self.assertTrue(logs[-1].endswith(" agent=thread-1"), logs)  # A UUIDv7 thread's random end.
        relay = relay_for("http://127.0.0.1:1", show_after=0)
        self.addCleanup(relay.server.server_close)
        relay.busy_answer("", BUSY)
        relay.busy_answer("child", BUSY)
        self.assertEqual(relay.answered("child", 200).child, "child")
        self.assertEqual(set(relay.runs), {""})  # A sub-agent's answer leaves the main task's run going.
        ended = [relay.answered("", 200)]
        for retries in (2, 3):
            for _ in range(retries):
                relay.busy_answer("", BUSY)
            ended.append(relay.answered("", 200))
        self.assertEqual([(n.retries, n.runs, n.total_retries) for n in ended], [(1, 1, 1), (2, 2, 3), (3, 3, 6)])
        self.assertAlmostEqual(ended[-1].total_seconds, sum(n.seconds for n in ended), places=6)
        self.assertIsNone(relay.answered("", 200))  # No run, nothing to end.

    def test_a_request_is_held_for_the_whole_window_then_codex_ends_the_turn(self):
        upstream = self.upstream([], then=(429, {}, BUSY), latency=0.02)
        logs = []
        started = time.monotonic()
        with relay_for(upstream.url, window=0.5, log=logs.append) as relay:
            first = post(relay.base_url)
            held = time.monotonic() - started
            second = post(relay.base_url)
        # One request held through the window, never handed back to retry; then back without Retry-After, so
        # Codex ends the turn at once.
        self.assertGreater(held, 0.5)
        self.assertGreater(len(upstream.seen), 10)
        for answer in (first, second):
            self.assertEqual((answer[0], answer[2]), (429, BUSY))
            self.assertIsNone(answer[1].get("Retry-After"))
        # Giving up ends the run: a later request of the thread starts a run and a window of its own.
        self.assertEqual(sum(line.startswith("acme busy began") for line in logs), 2)
        self.assertRegex(logs[-1], r"^acme busy gave up retries=\d+ limited=0 seconds=\d+$")

    def test_closing_the_relay_stops_a_held_request_from_going_upstream_again(self):
        upstream = self.upstream([], then=(429, {}, BUSY), latency=0.2)
        relay = relay_for(upstream.url).__enter__()
        answers = []

        def call():
            try:
                answers.append(post(relay.base_url, timeout=5))
            except OSError as exc:  # The relay closes the held connection without an answer.
                answers.append(exc)
        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        for _ in range(100):
            if upstream.seen:
                break
            threading.Event().wait(0.02)
        started = threading.Event()
        threading.Thread(target=lambda: (relay.__exit__(None, None, None), started.set()), daemon=True).start()
        self.assertTrue(started.wait(5))
        caller.join(5)
        self.assertIsInstance(answers[0], OSError)
        sent = len(upstream.seen)
        self.assertLessEqual(sent, 3)  # The try in flight at closing was the last.
        threading.Event().wait(0.5)
        self.assertEqual(len(upstream.seen), sent)

    def test_a_rate_limit_429_is_held_for_its_retry_after_and_other_errors_pass_through(self):
        # Acme over the key's request rate (#2304, 2026-11-02): Codex used to get these and gave up in 12 s.
        limit = {"Retry-After": "0.3", "x-ratelimit-limit": "120", "x-ratelimit-remaining": "0"}
        ok = (200, {}, b"data: x\n\n")
        upstream = self.upstream([(429, limit, b"{}"), (429, {}, BUSY), (429, limit, b"{}"), ok,
                                  (400, {}, b"boom"), (403, {}, b"quota exceeded")])
        notes, logs = [], []
        started = time.monotonic()
        with relay_for(upstream.url, show_after=0, notify=notes.append, log=logs.append) as relay:
            answer = post(relay.base_url)
            held = time.monotonic() - started
            failed, quota = post(relay.base_url), post(relay.base_url)
        self.assertEqual((answer[0], answer[2]), (200, b"data: x\n\n"))  # Codex never saw the three 429s.
        self.assertGreater(held, 0.6)  # Each rate-limit 429's Retry-After waited out, the capacity one not.
        self.assertLess(held, 3)
        self.assertEqual(notes[-1].state, RECOVERED)
        self.assertEqual((notes[-1].retries, notes[-1].limited, notes[-1].reason), (3, 2, BOTH.format("Acme")))
        self.assertEqual(logs[0], "acme busy began body={} retry_after=0.3 limit=120 remaining=0")
        self.assertRegex(logs[1], r"^acme busy ended status=200 retries=3 limited=2 seconds=\d+$")
        # Errors other than 429 and a passing 5xx, a spent daily quota's 403 among them, go to Codex as they came.
        self.assertEqual([(failed[0], failed[2]), (quota[0], quota[2])], [(400, b"boom"), (403, b"quota exceeded")])
        self.assertEqual(len(upstream.seen), 6)

    def test_a_redirect_goes_back_as_it_came_and_the_sk_never_follows_it(self):
        elsewhere = self.upstream([], then=(200, {}, b"followed"))
        moved = elsewhere.url + "/v1/responses"
        upstream = self.upstream([(302, {"Location": moved}, b"")])
        with relay_for(upstream.url) as relay:
            status, headers, body = post(relay.base_url)
        self.assertEqual((status, headers["Location"], body), (302, moved, b""))
        self.assertEqual((len(upstream.seen), elsewhere.seen), (1, []))  # Nothing reached the other address.

    def test_retry_after_is_waited_up_to_a_minute_and_what_a_run_was_is_named(self):
        self.assertIsNone(limit_wait({}))  # A capacity 429: sent again at once.
        self.assertEqual([limit_wait({"Retry-After": v}) for v in ("1", "0.5", "-3", "7200", "soon")],
                         [1, 0.5, 0, 60, 1])
        self.assertIsNone(BusyRelay.__init__.__kwdefaults__["window"])  # No time limit unless one is given.
        self.assertEqual([Busy("retrying", 4, 9, 1, 4, 9, "", limited).reason for limited in (0, 4, 1)],
                         [x.format("模型网关") for x in (REASON, LIMITED, BOTH)])

    def test_busy_detail_masks_emails_and_survives_a_body_that_is_not_json(self):
        self.assertEqual(busy_detail(json.dumps({"error": {"code": 7, "message": "quota of a@example.com\nused"}}).encode()),
                         "code=7 message=quota of <email> used")
        self.assertEqual(busy_detail(b"<html>busy</html>"), "body=<html>busy</html>")

    def test_an_unreachable_upstream_is_a_502_and_the_relay_closes_with_its_task(self):
        upstream = self.upstream([])
        url = upstream.url
        upstream.close()
        with relay_for(url) as relay:
            self.assertEqual(post(relay.base_url)[0], 502)
            base = relay.base_url
        with self.assertRaises(OSError):
            urllib.request.urlopen(base + "/v1/models", timeout=2)

    def test_a_capacity_error_inside_a_200_stream_is_held_like_a_capacity_429(self):
        failed = CREATED + (b'event: response.failed\ndata: {"type":"response.failed","response":{"error":'
                            b'{"code":"rate_limit_exceeded","message":"Rate limit reached"}}}\n\n')
        upstream = self.upstream([(200, SSE, THROUGHPUT), (200, SSE, failed), (429, {}, BUSY), (200, SSE, ANSWER)])
        logs = []
        with relay_for(upstream.url, log=logs.append) as relay:
            status, headers, body = post(relay.base_url)
        self.assertEqual((status, body), (200, ANSWER))  # The client saw neither failed stream.
        self.assertEqual(len(upstream.seen), 4)
        self.assertTrue(logs[0].startswith("acme busy began in-stream code=429 message=Requests have exceeded the "
                                           "throughput limit"), logs)
        self.assertRegex(logs[1], r"^acme busy ended status=200 retries=3 limited=0 seconds=\d+$")

    def test_other_streams_pass_through_unchanged(self):
        crlf = ANSWER.replace(b"\n", b"\r\n")
        other = CREATED + b'data: {"type":"response.failed","response":{"error":{"code":"server_error","message":"boom"}}}\n\n'
        late = ANSWER[:-1] + THROUGHPUT[len(CREATED):]  # A capacity error once the output began goes to the client.
        big = CREATED + b": " + b"x" * OPENING_BYTES + b"\n\n" + ANSWER[len(CREATED):]
        json_reply = (200, {"Content-Type": "application/json"}, b'{"error":{"message":"throughput limit"}}')
        for reply in [(200, SSE, crlf), (200, SSE, other), (200, SSE, late), (200, SSE, big), json_reply]:
            upstream = self.upstream([reply])
            with relay_for(upstream.url) as relay:
                status, _, body = post(relay.base_url)
            self.assertEqual((status, body, len(upstream.seen)), (200, reply[2], 1), reply[2][-80:])

    def test_a_held_stream_failure_past_the_window_goes_to_the_client_as_it_came(self):
        upstream = self.upstream([], then=(200, SSE, THROUGHPUT))
        notes = []
        with relay_for(upstream.url, window=0.2, show_after=0, notify=notes.append) as relay:
            status, _, body = post(relay.base_url)
        self.assertEqual((status, body), (200, THROUGHPUT))
        self.assertGreater(len(upstream.seen), 1)
        self.assertEqual(notes[-1].state, GAVE_UP)

    def test_a_client_that_hangs_up_mid_stream_closes_the_upstream_quietly(self):
        from unittest import mock
        chunks = iter([b"data: one\n\n", b"data: two\n\n"])
        response = mock.MagicMock(status=200, headers={"Content-Type": "text/event-stream"})
        response.__enter__.return_value = response
        response.read1.side_effect = lambda size: next(chunks, b"")
        handler = mock.Mock(headers={}, path="/v1/responses", command="POST")
        handler.wfile.write.side_effect = [None, BrokenPipeError()]
        handler.close_connection = False
        relay = relay_for("http://127.0.0.1:1")
        self.addCleanup(relay.server.server_close)
        with mock.patch("covey.backends.gateway.relay.NO_REDIRECT.open", return_value=response):
            relay.forward(handler, b"{}")  # Raised BrokenPipeError before.
        response.__exit__.assert_called_once()
        self.assertTrue(handler.close_connection)


    @NO_WAIT
    def test_a_passing_fault_before_the_first_byte_goes_up_again_at_most_twice(self):
        # A 502, then a stream that ends after its opening events: both sent again; the third answer reaches Codex.
        upstream = self.upstream([(502, {}, b"bad gateway"), (200, SSE, CREATED), (200, SSE, ANSWER)])
        logs = []
        with relay_for(upstream.url, log=logs.append) as relay:
            status, _, body = post(relay.base_url)
        self.assertEqual((status, body, len(upstream.seen)), (200, ANSWER, 3))
        self.assertEqual([line.split(" (")[0] for line in logs], ["acme passing fault, sent again in 0s"] * 2)
        self.assertIn("(1/2) status=502 body=bad gateway", logs[0])
        self.assertIn("(2/2) empty stream", logs[1])
        # Still failing after two more tries: the last answer goes on, and nothing is sent a fourth time. A 503 as it
        # came; a stream still empty ends on the error event of a stream the upstream cut off, which Codex tries again.
        cut_off = stream_failure("openai", DROPPED, blocked=False)
        for last, passed in [((503, {}, b"still down"), b"still down"), ((200, SSE, b""), cut_off)]:
            upstream = self.upstream([last, last, last])
            with relay_for(upstream.url) as relay:
                status, _, body = post(relay.base_url)
            self.assertEqual((status, body, len(upstream.seen)), (last[0], passed, 3))
        # Not a passing fault: a 501 and a 400 go on at once.
        for other in [(501, {}, b"no"), (400, {}, b"bad")]:
            upstream = self.upstream([other])
            with relay_for(upstream.url) as relay:
                self.assertEqual(post(relay.base_url)[0], other[0])
            self.assertEqual(len(upstream.seen), 1)

    @NO_WAIT
    def test_a_compressed_stream_is_asked_for_as_it_is_and_never_sent_again_for_looking_empty(self):
        # The client asks for gzip; the relay asks the upstream for the answer as it is. An upstream that compresses
        # a short stream anyway has its answer passed on once, not read as an empty stream and sent three times.
        import gzip
        packed = gzip.compress(ANSWER)
        upstream = self.upstream([(200, {**SSE, "Content-Encoding": "gzip"}, packed)],
                                 then=(200, {**SSE, "Content-Encoding": "gzip"}, packed))
        logs = []
        with relay_for(upstream.url, log=logs.append) as relay:
            status, headers, body = post(relay.base_url, headers={"Accept-Encoding": "gzip, br"})
        self.assertEqual((status, headers["Content-Encoding"], gzip.decompress(body)), (200, "gzip", ANSWER))
        self.assertEqual(len(upstream.seen), 1, logs)
        self.assertEqual(upstream.seen[0][1]["Accept-Encoding"], "identity")
        self.assertEqual(logs, [])

    def test_a_content_block_before_the_first_byte_is_an_invalid_request_sent_once(self):
        logs = []
        for reply in [(500, {}, BLOCKED_500), (200, SSE, CREATED + BLOCKED_EVENT)]:
            upstream = self.upstream([reply])
            with relay_for(upstream.url, log=logs.append) as relay:
                status, _, body = post(relay.base_url)
            self.assertEqual(len(upstream.seen), 1)  # Never sent again: the same request gets the same block.
            self.assertEqual((status, json.loads(body)), (400, {"error": {
                "type": "invalid_request_error", "code": "invalid_prompt", "message": PROHIBITED}}))
        self.assertEqual(logs, ["acme content blocked, answered as an invalid request status=500",
                                "acme content blocked, answered as an invalid request status=200"])
        # Claude Code's and agy's wires.
        self.assertEqual(blocked_response("anthropic", "x"),
                         (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}))
        self.assertEqual(blocked_response("gemini", "x"),
                         (400, {"error": {"code": 400, "message": "x", "status": "INVALID_ARGUMENT"}}))

    def test_once_the_client_has_bytes_a_block_is_an_in_stream_invalid_request(self):
        delta = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"prohibited content is"}\n\n'
        stream = CREATED + delta + BLOCKED_EVENT.replace(b"\n", b"\r\n")
        upstream = self.upstream([(200, SSE, stream)])
        with relay_for(upstream.url) as relay:
            status, _, body = post(relay.base_url)
        self.assertEqual(len(upstream.seen), 1)
        # Everything before passes byte for byte (a delta that only mentions the words too); the error event becomes an
        # invalid_prompt, which Codex does not retry.
        self.assertEqual((status, body), (200, CREATED + delta + stream_failure("openai", PROHIBITED, blocked=True)))
        self.assertIn(b'"code": "invalid_prompt"', body)

    def test_an_upstream_that_breaks_off_mid_stream_ends_it_with_an_error_event(self):
        delta = b'data: {"type":"response.output_text.delta","delta":"o"}\n\n'
        chunks = iter([CREATED, delta + b'data: {"type":"response.output_text.delta","delta":"k', ConnectionResetError()])

        def read1(size):
            chunk = next(chunks, b"")
            if isinstance(chunk, Exception):
                raise chunk
            return chunk

        response = mock.MagicMock(status=200, headers={"Content-Type": "text/event-stream"})
        response.__enter__.return_value = response
        response.read1.side_effect = read1
        handler = mock.Mock(headers={}, path="/v1/responses", command="POST")
        handler.close_connection = False
        logs = []
        relay = relay_for("http://127.0.0.1:1", log=logs.append)
        self.addCleanup(relay.server.server_close)
        with mock.patch("covey.backends.gateway.relay.NO_REDIRECT.open", return_value=response):
            relay.forward(handler, b"{}")
        written = b"".join(call.args[0] for call in handler.wfile.write.call_args_list)
        # The half event is dropped; a server_error the client may retry ends the stream.
        self.assertEqual(written, CREATED + delta + stream_failure("openai", "upstream stream ended early", blocked=False))
        self.assertTrue(handler.close_connection)
        self.assertEqual(logs, ["acme upstream dropped mid-answer: ConnectionResetError"])

    def test_a_stream_closed_before_its_last_event_ends_on_an_error_event(self):
        # A clean close is no answer's end on its own: only response.completed (or another of STREAM_ENDS) is. Codex
        # tries a server_error again; the half event the upstream was sending is dropped, as Codex would drop it.
        delta = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"o"}\n\n'
        half = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"k'
        cut_off = stream_failure("openai", DROPPED, blocked=False)
        mixed = {"Content-Type": "Text/Event-Stream; charset=utf-8"}  # An event stream in any case.
        for headers, sent, passed in [(SSE, CREATED + delta, CREATED + delta + cut_off),
                                      (SSE, CREATED + delta + half, CREATED + delta + cut_off),
                                      (mixed, CREATED + delta, CREATED + delta + cut_off),
                                      (mixed, CREATED + delta + BLOCKED_EVENT,
                                       CREATED + delta + stream_failure("openai", PROHIBITED, blocked=True)),
                                      (SSE, ANSWER, ANSWER)]:
            with self.subTest(headers=headers, sent=sent[-60:]):
                logs = []
                upstream = self.upstream([(200, headers, sent)])
                with relay_for(upstream.url, log=logs.append) as relay:
                    status, _, body = post(relay.base_url)
                self.assertEqual((status, body, len(upstream.seen)), (200, passed, 1))
                ended_early = passed.endswith(cut_off)
                early = "acme upstream ended early: the stream closed before its last event"
                self.assertEqual(logs, [early] * ended_early)

    def test_an_upstream_that_drops_after_the_last_event_leaves_the_answer_whole(self):
        chunks = iter([ANSWER, ConnectionResetError()])

        def read1(size):
            chunk = next(chunks, b"")
            if isinstance(chunk, Exception):
                raise chunk
            return chunk

        response = mock.MagicMock(status=200, headers={"Content-Type": "text/event-stream"})
        response.__enter__.return_value = response
        response.read1.side_effect = read1
        handler = mock.Mock(headers={}, path="/v1/responses", command="POST")
        handler.close_connection = False
        logs = []
        relay = relay_for("http://127.0.0.1:1", log=logs.append)
        self.addCleanup(relay.server.server_close)
        with mock.patch("covey.backends.gateway.relay.NO_REDIRECT.open", return_value=response):
            relay.forward(handler, b"{}")
        written = b"".join(call.args[0] for call in handler.wfile.write.call_args_list)
        self.assertEqual(written, ANSWER)  # No error after response.completed: Codex would run a finished turn again.
        self.assertTrue(handler.close_connection)
        self.assertEqual(logs, ["acme upstream dropped after the stream's last event: ConnectionResetError"])

    def test_upstream_words_in_the_log_have_credentials_and_emails_hidden(self):
        said = json.dumps({"error": {"code": "401", "message": "key Bearer sk-live-1234 of ops@example.com, "
                                                                "token=abc123 refused"}}).encode()
        line = busy_detail(said)
        self.assertEqual(line, "code=401 message=key Bearer [已隐藏] of <email>, token=[已隐藏] refused")
        self.assertEqual(masked("x" * 400, 300), "x" * 299 + "…")


class StreamGuardEndTests(unittest.TestCase):
    """Whether a stream got to its last event, read event by event as it passes, also for an event too long to hold
    (GUARD_PENDING) and whatever way the reads split it."""

    BIG = "x" * (GUARD_PENDING + 5000)

    def run_guard(self, wire, data, cuts):
        """``data`` fed in pieces cut at ``cuts``: (finished, bytes passed on, the guard)."""
        guard, out, start = StreamGuard(wire), b"", 0
        for cut in [*cuts, len(data)]:
            out += guard.feed(data[start:cut])
            start = cut
        out += guard.close()
        return guard.finished, out, guard

    def splits(self, data, *marks):
        """Read cuts to try: none, every 4093 bytes, and one just inside each of ``marks`` (an event boundary or a
        key split between two reads)."""
        yield ()
        yield tuple(range(4093, len(data), 4093))
        for mark in marks:
            if mark in data:
                at = data.rindex(mark)
                yield tuple(sorted({1000, at + 1, at + len(mark) - 1}))

    def test_an_answer_whose_last_event_is_too_long_to_hold_is_still_whole(self):
        delta = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"o"}\n\n'
        output = [{"type": "message", "content": [{"type": "output_text", "text": self.BIG}]}]
        named = ("event: response.completed\ndata: " + json.dumps(
            {"type": "response.completed", "response": {"output": output}}) + "\n\n").encode()
        # No event line, keys sorted: its own type comes last, after the nested ones.
        sorted_keys = ("data: " + json.dumps({"response": {"output": output}, "sequence_number": 9,
                                             "type": "response.completed"}, sort_keys=True) + "\n\n").encode()
        for last in (named, sorted_keys):
            data = delta + last
            for cuts in self.splits(data, b"\n\n", b'"type": "response.completed"'):
                with self.subTest(event=last[:20], cuts=cuts[:3]):
                    finished, out, _ = self.run_guard("openai", data, cuts)
                    self.assertEqual((finished, out), (True, data))

    def test_an_answer_cut_off_inside_or_after_an_event_too_long_to_hold_is_not(self):
        call = ("event: response.output_item.done\ndata: " + json.dumps({"type": "response.output_item.done", "item": {
            "type": "function_call", "arguments": json.dumps({"type": "response.completed", "content": self.BIG})}})
            + "\n\n").encode()
        for data in (call, call[:-5000]):
            for cuts in self.splits(data, b"\n\n"):
                with self.subTest(whole=data is call, cuts=cuts[:3]):
                    finished, out, guard = self.run_guard("openai", data, cuts)
                    self.assertEqual((finished, out), (False, data))
                    # The error is an event of its own, even after an event passed on half.
                    self.assertEqual(guard.dropped(), b"\n\n" * (data is not call) + stream_failure(
                        "openai", DROPPED, blocked=False))

    def test_a_gemini_stream_ends_on_a_finish_reason_not_on_an_error_or_its_words(self):
        def chunk(obj):
            return ("data: " + json.dumps(obj) + "\r\n\r\n").encode()

        text = chunk({"candidates": [{"content": {"parts": [{"text": 'it said "finishReason"'}]}}]})
        finish = chunk({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]})
        enveloped = chunk({"response": {"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}})
        big_call = chunk({"candidates": [{"content": {"parts": [{"functionCall": {"name": "write_file", "args": {
            "content": self.BIG}}}]}, "finishReason": "STOP"}]})
        # A prompt the upstream blocked has no candidates, only its feedback: a whole answer, not a cut one.
        prompt_blocked = chunk({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})
        prompt_blocked_enveloped = chunk({"response": {"promptFeedback": {"blockReason": "SAFETY"}}})
        unfinished = chunk({"candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": None}]})
        for data, finished in [(text + finish, True), (text + enveloped, True), (text, False),
                               (text + chunk({"error": {"code": 500, "message": "boom"}}), False),
                               (text + big_call, True), (text + big_call[:-3000], False),
                               (prompt_blocked, True), (prompt_blocked_enveloped, True), (text + unfinished, False)]:
            for cuts in self.splits(data, b"\r\n\r\n", b'"finishReason"'):
                with self.subTest(data=data[-40:], cuts=cuts[:3]):
                    self.assertEqual(self.run_guard("gemini", data, cuts)[0], finished)

    def test_a_last_event_the_upstream_closed_on_ends_the_stream_only_when_its_data_came_whole(self):
        """Before, a last event closed on without its blank line was read for its name alone: one cut inside its data
        passed for the stream's end, and the client got neither that event nor an error."""
        text = (b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
                b'"delta":{"type":"text_delta","text":"Hel"}}\n\n')
        gemini_text = b'data: {"candidates": [{"content": {"parts": [{"text": "Let me write it."}]}}]}\r\n\r\n'
        gemini_last = (b'data: {"candidates": [{"content": {"parts": [{"functionCall": {"name": "write_file", "args": '
                       b'{"path": "a.py"}}}]}, "finishReason": "STOP"}]}')
        big = ("event: response.completed\ndata: " + json.dumps({"type": "response.completed", "response": {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": self.BIG}]}]}})).encode()
        cases = [
            # (wire, what came before, the last event as the upstream closed on it, whether it ended the stream)
            ("anthropic", text, b'event: message_delta\ndata: {"type":"message_del', False),
            ("anthropic", text, b'event: message_stop\ndata: {"type":"message_stop"}', True),
            ("openai", b"", b'event: response.completed\ndata: {"type":"response.compl', False),
            ("openai", b"", b"data: [DONE]", True),
            ("openai", b"", big[:-5000], False),  # Too long to hold, and cut: its name alone does not end it.
            ("gemini", gemini_text, gemini_last[:-7], False),  # Cut inside its "finishReason": "STOP".
            ("gemini", gemini_text, gemini_last, True),
        ]
        for wire, before, last, finished in cases:
            with self.subTest(wire=wire, last=last[-25:]):
                got, out, _ = self.run_guard(wire, before + last, ())
                self.assertEqual(got, finished)
                # The client reads a whole last event; a cut one goes nowhere, as an SSE client would drop it.
                expected = before + last + b"\n\n" if finished else (before + last if len(last) > GUARD_PENDING
                                                                     else before)
                self.assertEqual(out, expected)
        # A whole last event is read like any other: a content-safety block in it is still an invalid request.
        said = "The request violates prohibited content guidelines"
        blocks = [("anthropic", text, ('event: error\ndata: ' + json.dumps(
                       {"type": "error", "error": {"type": "api_error", "message": said}})).encode()),
                  ("gemini", gemini_text, ("data: " + json.dumps(
                      {"error": {"code": 400, "message": said, "status": "PROHIBITED_CONTENT"}})).encode())]
        for wire, before, last in blocks:
            with self.subTest(wire=wire, blocked=True):
                got, out, _ = self.run_guard(wire, before + last, ())
                self.assertEqual((got, out), (True, before + stream_failure(wire, said, blocked=True)))

    def test_an_anthropic_stream_ends_on_message_delta_message_stop_or_an_error(self):
        delta = (b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
                 b'"delta":{"type":"text_delta","text":"message_stop"}}\n\n')
        for last, finished in [(b'event: message_stop\ndata: {"type":"message_stop"}\n\n', True),
                               (b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":'
                                b'"end_turn"}}\n\n', True),
                               (b'event: error\ndata: {"type":"error","error":{"type":"api_error"}}\n\n', True),
                               (b'event: ping\ndata: {"type": "ping"}\n\n', False), (b"", False)]:
            with self.subTest(last=last[:20]):
                self.assertEqual(self.run_guard("anthropic", delta + last, ())[0], finished)


if __name__ == "__main__":
    unittest.main()
