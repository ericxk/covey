"""Official refusal/fallback propagation and per-task stopping, without model calls."""
import dataclasses
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from support.fake_backends import CLAUDE_JSONL, RUN, SID, OTHER, assistant, codex_context, result
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.claude.completion import ClaudeReplyState
from covey.backends.claude.policy import implicit_safety_signal, policy_signal
from covey.core.model_policy import policy_summary, stop_detail
from covey.core.harness import RunCallbacks, RunInputs, RunRequest
from covey.core.result import ExecutionOutcome
from covey.core.process import process_identity
from covey.app.turns.auto_retry import plan
from covey.app.turns.outbox import retry_label


# The task timeout of a fake-CLI run is a safety net, not what a test checks: it starts when the process is spawned and
# also covers the fake CLI's Python start-up. On a loaded machine (load 350 on 240 cores) 5 s is not enough and the run
# ends "timeout" before it reads the refusal. Every scenario here ends by itself or is stopped by the policy stop, so a
# long limit costs no time when the code is right (a regression fails on its assertion, not by waiting for it).
WIRE_TIMEOUT = 120


def refusal(category="cyber", **extra):
    return {"type": "stream_event", "session_id": SID, "event": {"type": "message_delta", "delta": {
        "stop_reason": "refusal", "stop_details": {"type": "refusal", "category": category, "explanation": "PRIVATE"}}}, **extra}


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ctx = codex_context(self.root, "stream-json")

    def state(self):
        state = ClaudeReplyState(self.ctx, run_id=RUN)
        state.accept({"type": "system", "subtype": "init", "session_id": SID})
        return state

    def test_only_explicit_live_envelopes_trigger(self):
        for row in (assistant("cyber frontier_llm fallback"),
                    {"type": "user", "message": {"stop_reason": "refusal"}},
                    {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"type": "fallback"}}]}},
                    refusal(isReplay=True),
                    {"type": "assistant", "message": {"model": "claude-opus-5"}}):
            self.assertIsNone(policy_signal(row))
        state = self.state()
        state.accept(refusal(session_id=OTHER))
        self.assertIsNone(state.policy_event)

    def test_root_child_and_whole_refusal_latch_before_later_success(self):
        child = refusal("frontier_llm", parent_tool_use_id="child-1")
        for rows in ((refusal(),), (child, refusal("frontier_llm", parent_tool_use_id="child-2")), (child, refusal()),
                     ({"type": "assistant", "session_id": SID, "message": {"id": "msg-1", "stop_reason": "refusal"}},),
                     (result(stop_reason="refusal"),)):
            with self.subTest(rows=rows):
                state = self.state()
                for row in rows:
                    state.accept(row)
                state.accept(assistant())
                state.accept(result())
                ended = state.finish(0, cleanup=True)
                self.assertEqual(ended.outcome.error_code, "policy_refusal")
                self.assertFalse(ended.outcome.resume_allowed)
                self.assertIsNone(ended.public_reply)
                self.assertNotIn("PRIVATE", ended.outcome.failure_reply())
                self.assertIsNone(plan(None, None, None, SimpleNamespace(outcome=ended.outcome)))

    def test_a_subagents_first_refusal_is_let_through_and_the_next_one_stops(self):
        """C1 (2026-11-18): one of four subagents refused stopped the turn and the other three with it. The first
        subagent refusal of a task is let through, seen once however many rows say it; the next stops the turn."""
        seen = []
        state = ClaudeReplyState(self.ctx, run_id=RUN, on_policy=lambda signal, tolerated: seen.append(
            (signal["child_id"], tolerated)))
        state.accept({"type": "system", "subtype": "init", "session_id": SID})
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        state.accept({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-1",
                      "message": {"id": "msg-child", "stop_reason": "refusal", "content": []}})
        self.assertIsNone(state.policy_event)
        self.assertEqual(seen, [("child-1", True)])
        state.accept(assistant())
        state.accept(result())
        state.accept({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})
        ended = state.finish(0, cleanup=True)
        self.assertEqual(ended.outcome.status, "completed")
        self.assertIsNotNone(ended.public_reply)
        for second in (refusal("cyber", parent_tool_use_id="child-2"), refusal("cyber")):
            with self.subTest(second=second):
                state = ClaudeReplyState(self.ctx, run_id=RUN)
                state.accept({"type": "system", "subtype": "init", "session_id": SID})
                state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
                state.accept(second)
                self.assertEqual(state.policy_event["category"], "cyber")
                state.accept(assistant())
                state.accept(result())
                self.assertEqual(state.finish(0, cleanup=True).outcome.error_code, "policy_refusal")

    def test_the_wire_lets_one_subagent_refusal_through_and_says_who_and_doing_what(self):
        def run(scenario):
            events = []
            ctx = dataclasses.replace(self.ctx, timeout=WIRE_TIMEOUT,
                                      backend_cmd=[sys.executable, str(CLAUDE_JSONL), scenario])
            answer = ClaudeBackend().run(RunRequest(ctx, "synthetic", callbacks=RunCallbacks(
                event=lambda kind, data, control: events.append((kind, data))),
                inputs=RunInputs(threading.Event(), run_id=RUN)))
            return answer, [data for kind, data in events if kind == "policy_tolerated"]
        answer, tolerated = run("policy-child-once")
        self.assertEqual(answer.outcome.status, "completed")
        self.assertEqual(answer.text, "主任务绕开了被拦的那块")
        self.assertEqual([row["text"] for row in tolerated],
                         ["子代理「标注第 1 块」在读 chunk01.txt 第 1201–1600 行时被拦（网络安全类），主任务继续"])
        self.assertNotIn("PRIVATE", json.dumps(tolerated, ensure_ascii=False))
        answer, tolerated = run("policy-child-refusal")
        self.assertEqual(answer.outcome.error_code, "policy_refusal")
        self.assertEqual(len(tolerated), 1)
        self.assertIn("本轮已停止：子代理「标注第 2 块」在读 chunk02.txt 第 1201–1600 行时被拦（网络安全类）。"
                      "这是本任务第 2 次被拦（之前子代理「标注第 1 块」在读 chunk01.txt 第 1201–1600 行时被拦过一次）",
                      answer.outcome.failure_reply(answer.failure_detail))
        self.assertTrue(answer.text.startswith("本轮已停止：子代理「标注第 2 块」"))
        answer, _ = run("policy-child-main")
        self.assertEqual(answer.outcome.policy_event["scope"], "main")
        self.assertIn("本轮已停止：主任务", answer.text)

    def test_fallback_blocks_and_iterations_are_not_name_comparisons(self):
        block = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"},
                 "trigger": {"type": "refusal", "category": "frontier_llm"}}
        for row in ({"type": "assistant", "message": {"content": [block]}},
                    {"type": "stream_event", "event": {"type": "content_block_start", "content_block": block}},
                    {"type": "assistant", "message": {"usage": {"iterations": [{"type": "fallback_message"}]}}}):
            event = policy_signal(row)
            self.assertEqual(event["kind"], "fallback")
            self.assertTrue(ExecutionOutcome("cancelled", "policy_fallback", policy_event=event).is_policy_stop)

    def test_cleanup_failure_keeps_reason_and_blocks_every_automatic_retry(self):
        state = self.state()
        state.accept(refusal("frontier_llm"))
        ended = state.finish(1, cleanup=False, failure=("timed_out", "settle_timeout"))
        self.assertIn("清理尚未确认", ended.outcome.failure_reply())
        self.assertIn("前沿模型类", ended.outcome.failure_reply())
        self.assertIsNone(plan(None, None, None, SimpleNamespace(outcome=ended.outcome)))
        self.assertEqual(retry_label({"policy_stop": state.policy_event, "delivery_ok": True}), "")

    def test_diagnostics_store_metadata_without_original_explanation(self):
        state = self.state()
        state.accept(refusal())
        state.finish(1, cleanup=True)
        path = self.ctx.state_dir / "claude-diagnostics" / (RUN + ".json")
        text = path.read_text()
        self.assertEqual(json.loads(text)["policy_event"]["category"], "cyber")
        self.assertNotIn("PRIVATE", text)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        # The upstream's own words: kept apart, as private, for whoever looks into the refusal; never in the main file.
        words = path.with_name(RUN + ".explanation.json")
        self.assertEqual(json.loads(words.read_text())["explanations"][0]["explanation"], "PRIVATE")
        self.assertEqual(words.stat().st_mode & 0o777, 0o600)

    def test_a_delta_refusal_takes_its_response_and_model_from_the_message_start(self):
        """A message_delta names neither its response nor its model: with an empty id, every later refusal of the same
        subagent read as the one let through, and a second refusal was let through too."""
        def start(child, ident, model="claude-sonnet-5-5"):
            return {"type": "stream_event", "session_id": SID, "parent_tool_use_id": child,
                    "event": {"type": "message_start", "message": {"id": ident, "model": model}}}
        state = self.state()
        state.accept(start("child-1", "msg-1"))
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        self.assertIsNone(state.policy_event)
        self.assertEqual((state.policy_tolerated["response_id"], state.policy_tolerated["source_model"]),
                         ("msg-1", "claude-sonnet-5-5"))
        state.accept({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-1",
                      "message": {"id": "msg-1", "model": "claude-sonnet-5-5", "stop_reason": "refusal", "content": []}})
        self.assertIsNone(state.policy_event)  # The same refusal as its message: still one.
        state.accept(start("child-1", "msg-2"))
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        self.assertEqual(state.policy_event["response_id"], "msg-2")
        self.assertEqual(state.finish(0, cleanup=True).outcome.error_code, "policy_refusal")

    def test_the_let_through_refusal_keeps_the_response_its_message_names(self):
        state = self.state()
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))  # No message_start: no id yet.
        state.accept({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-1",
                      "message": {"id": "msg-1", "stop_reason": "refusal", "content": []}})
        self.assertIsNone(state.policy_event)
        self.assertEqual(state.policy_tolerated["response_id"], "msg-1")
        state.accept({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-1",
                      "message": {"id": "msg-2", "stop_reason": "refusal", "content": []}})
        self.assertEqual(state.policy_event["response_id"], "msg-2")

    def test_a_new_response_after_an_id_less_refusal_let_through_is_another_one(self):
        """The refusal let through came as a delta before any message_start (no id): it matched any later response of
        its subagent, and a refusal of the next response, its id filled from that response's start, was let through."""
        state = self.state()
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        self.assertEqual(state.policy_tolerated["response_id"], "")
        state.accept({"type": "stream_event", "session_id": SID, "parent_tool_use_id": "child-1",
                      "event": {"type": "message_start", "message": {"id": "msg-2", "model": "claude-sonnet-5-5"}}})
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        self.assertEqual(state.policy_event["response_id"], "msg-2")

    def test_an_api_error_refusal_borrows_no_response_and_a_second_one_stops(self):
        """An API error's refusal (one row, no response of its own) took the id and model of the agent's last finished
        response; one with no id matched any later refusal of its subagent, so two of them were let through."""
        def start(child, ident):
            return {"type": "stream_event", "session_id": SID, **({"parent_tool_use_id": child} if child else {}),
                    "event": {"type": "message_start", "message": {"id": ident, "model": "claude-opus-5-5"}}}

        def stop(child):
            return {"type": "stream_event", "session_id": SID, **({"parent_tool_use_id": child} if child else {}),
                    "event": {"type": "message_stop"}}

        def api_error(child, status=400):
            body = {"type": "error", "error": {"type": "invalid_request_error",
                                               "stop_details": {"type": "refusal", "category": "cyber"}}}
            return {"type": "assistant", "session_id": SID, "isApiErrorMessage": True,
                    **({"parent_tool_use_id": child} if child else {}),
                    "message": {"model": "<synthetic>", "content": [
                        {"type": "text", "text": f"API Error: {status} " + json.dumps(body)}]}}
        # After a finished response of the subagent.
        state = self.state()
        state.accept(start("child-1", "msg-ok-1"))
        state.accept(stop("child-1"))
        state.accept(api_error("child-1"))
        self.assertEqual((state.policy_tolerated["response_id"], state.policy_tolerated["source_model"]), ("", ""))
        state.accept(api_error("child-1"))
        self.assertEqual(state.policy_event["evidence"], "http_refusal")
        # With no response before them at all.
        state = self.state()
        state.accept(api_error("child-1", 400))
        self.assertIsNone(state.policy_event)
        state.accept(api_error("child-1", 403))
        self.assertIsNotNone(state.policy_event)
        # The main task's, after its finished response: it is no part of that response.
        state = self.state()
        state.accept(start(None, "msg-main-ok"))
        state.accept(stop(None))
        state.accept(api_error(None, 403))
        self.assertEqual((state.policy_event["response_id"], state.policy_event["source_model"]), ("", ""))
        # Not even while a response is under way: only a stream event's refusal is that response's.
        state = self.state()
        state.accept(start("child-1", "msg-open"))
        state.accept(api_error("child-1"))
        self.assertEqual(state.policy_tolerated["response_id"], "")

    def test_the_refusal_let_through_keeps_its_words_once(self):
        state = self.state()
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))  # No id yet.
        state.accept({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-1",
                      "message": {"id": "msg-1", "model": "claude-sonnet-5-5", "stop_reason": "refusal", "content": [],
                                  "stop_details": {"type": "refusal", "category": "frontier_llm",
                                                   "explanation": "PRIVATE"}}})
        self.assertEqual([(item["response_id"], item["source_model"], item["explanation"])
                          for item in state.policy_explanations], [("msg-1", "claude-sonnet-5-5", "PRIVATE")])

    def test_a_completed_turn_that_let_a_refusal_through_keeps_its_diagnostics(self):
        state = self.state()
        state.accept(refusal("frontier_llm", parent_tool_use_id="child-1"))
        state.accept(assistant())
        state.accept(result())
        state.accept({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})
        self.assertEqual(state.finish(0, cleanup=True).outcome.status, "completed")
        saved = json.loads((self.ctx.state_dir / "claude-diagnostics" / (RUN + ".json")).read_text())
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["policy_tolerated"][0]["child_id"], "child-1")
        self.assertNotIn("policy_event", saved)

    def test_the_stop_names_the_model_refused(self):
        event = {"kind": "refusal", "category": "frontier_llm", "source_model": "claude-sonnet-5-5", "target_model": "",
                 "scope": "subagent", "child_id": "c", "response_id": "m", "evidence": "refusal_stop"}
        self.assertIn("被拦（前沿模型类，被拦模型 Sonnet 5.5）", stop_detail(event, "一个子代理"))
        self.assertIn("（前沿模型类，被拦模型 Sonnet 5.5）", policy_summary(event))
        self.assertNotIn("被拦模型", policy_summary({**event, "source_model": ""}))

    def test_any_4xx_api_error_with_a_refusal_is_one(self):
        for status in ("400", "403", "451"):
            row = {"type": "assistant", "session_id": SID, "isApiErrorMessage": True, "message": {"content": [
                {"type": "text", "text": f"API Error: {status} " + json.dumps({"type": "error", "error": {
                    "type": "invalid_request_error", "stop_details": {"type": "refusal", "category": "cyber"}}})}]}}
            with self.subTest(status=status):
                self.assertEqual(policy_signal(row)["evidence"], "http_refusal")
        row["message"]["content"][0]["text"] = "API Error: 500 " + json.dumps({"type": "error", "error": {
            "stop_details": {"type": "refusal"}}})
        self.assertIsNone(policy_signal(row))

    def test_a_bare_safety_word_in_an_error_is_no_signal(self):
        for words in ("thread safety violation in worker pool", "safety check failed: lockfile changed"):
            with self.subTest(words=words):
                self.assertEqual(implicit_safety_signal({"type": "result", "is_error": True, "result": words}), (None, ""))
        signal, token = implicit_safety_signal({"type": "result", "is_error": True, "finish_reason": "SAFETY"})
        self.assertEqual((signal["kind"], token), ("refusal", "SAFETY"))
        signal, token = implicit_safety_signal({"type": "result", "is_error": True, "result": "PROHIBITED_CONTENT"})
        self.assertEqual(token, "PROHIBITED_CONTENT")

    def test_a_subagent_transcript_of_the_turn_is_read_for_a_refusal(self):
        from covey.backends.claude.policy import subagent_safety_signal

        folder = Path(self.tmp.name) / "subagents"
        folder.mkdir()
        refused = {"type": "assistant", "message": {"id": "msg-9", "model": "claude-sonnet-5-5", "stop_reason": "refusal",
                                                    "stop_details": {"type": "refusal", "category": "frontier_llm"},
                                                    "content": []}}
        (folder / "agent-a1.jsonl").write_text(
            json.dumps({"type": "user", "message": {"content": "go"}}) + "\n" + json.dumps(refused) + "\n")
        (folder / "agent-a1.meta.json").write_text(json.dumps({"toolUseId": "toolu_1", "description": "标注"}))
        signal, _ = subagent_safety_signal(folder, started_at=time.time() - 60)
        self.assertEqual((signal["scope"], signal["child_id"], signal["source_model"], signal["category"]),
                         ("subagent", "toolu_1", "claude-sonnet-5-5", "frontier_llm"))
        # The refusal the stream let through already did not end the turn.
        self.assertEqual(subagent_safety_signal(folder, started_at=time.time() - 60, skip=signal), (None, ""))
        self.assertEqual(subagent_safety_signal(folder, started_at=time.time() + 600), (None, ""))
        # Known by its response: without the meta file the transcript's agent has another name, still the same one.
        (folder / "agent-a1.meta.json").unlink()
        self.assertEqual(subagent_safety_signal(folder, started_at=time.time() - 60, skip=signal), (None, ""))
        # An API error's refusal after it names no response: another one, not the one let through.
        api_error = {"type": "assistant", "isApiErrorMessage": True, "message": {"content": [{"type": "text", "text": (
            "API Error: 403 " + json.dumps({"type": "error", "error": {"stop_details": {"type": "refusal",
                                                                                       "category": "cyber"}}}))}]}}
        (folder / "agent-a1.jsonl").write_text("".join(json.dumps(row) + "\n" for row in (
            {"type": "user", "message": {"content": "go"}}, refused, api_error)))
        (folder / "agent-a1.meta.json").write_text(json.dumps({"toolUseId": "toolu_1", "description": "标注"}))
        found, _ = subagent_safety_signal(folder, started_at=time.time() - 60, skip=signal)
        self.assertEqual((found["evidence"], found["category"]), ("http_refusal", "cyber"))
        # The one let through was that API error (no id): the transcript's row is it.
        self.assertEqual(subagent_safety_signal(folder, started_at=time.time() - 60, skip=found), (None, ""))
        self.assertIsNotNone(subagent_safety_signal(folder, started_at=time.time() - 60,
                                                    skip={**found, "category": "frontier_llm"})[0])

    def test_wire_event_stops_cli_and_never_delivers_later_success(self):
        for scenario in ("policy-refusal", "policy-child-refusal", "policy-fallback", "policy-child-fallback"):
            with self.subTest(scenario=scenario):
                processes, saved = [], []
                ctx = dataclasses.replace(self.ctx, timeout=WIRE_TIMEOUT,
                                          backend_cmd=[sys.executable, str(CLAUDE_JSONL), scenario])
                answer = ClaudeBackend().run(RunRequest(ctx, "synthetic", callbacks=RunCallbacks(
                    process=processes.append, verified_reply=saved.append), inputs=RunInputs(threading.Event(), run_id=RUN)))
                self.assertEqual(answer.outcome.status, "cancelled")
                self.assertEqual(answer.outcome.error_code, "policy_" + ("fallback" if "fallback" in scenario else "refusal"))
                self.assertIsNone(answer.public_reply)
                self.assertFalse(any(saved))
                self.assertTrue(all(p.poll() is not None for p in processes))
                self.assertNotIn("LATER SUCCESS", answer.outcome.failure_reply())

    def test_policy_metadata_cannot_authorize_completed_or_resumable_reply(self):
        event = policy_signal(refusal())
        with self.assertRaises(ValueError):
            ExecutionOutcome("completed", policy_event=event)
        with self.assertRaises(ValueError):
            ExecutionOutcome("cancelled", policy_event={**event, "category": "<script>"})
        stopped = ExecutionOutcome("cancelled", "policy_refusal", True, True, True, policy_event=event)
        self.assertFalse(stopped.delivery_authorized)
        self.assertEqual(stopped.to_dict()["policy_event"], event)

    def test_ordinary_saved_outcomes_keep_their_wire_shape(self):
        # Every release a rollback may reach reads policy_event (none from before it runs since 0.2.0): always written.
        ordinary = ExecutionOutcome("completed", "", True, True, True, True)
        fields = {"status", "error_code", "identity_confirmed", "cleanup_confirmed",
                  "protection_confirmed", "resume_allowed", "reply_fingerprint", "policy_event"}
        self.assertEqual(set(ordinary.to_dict()), fields)
        self.assertIsNone(ordinary.to_dict()["policy_event"])
        self.assertEqual(ExecutionOutcome(**ordinary.to_dict()), ordinary)

    def test_policy_stop_kills_a_child_that_ignores_term_not_another_task(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        try:
            ctx = dataclasses.replace(self.ctx, timeout=WIRE_TIMEOUT,
                backend_cmd=[sys.executable, str(CLAUDE_JSONL), "policy-child-survivor"])
            answer = ClaudeBackend().run(RunRequest(ctx, "synthetic", inputs=RunInputs(threading.Event(), run_id=RUN)))
            self.assertEqual(answer.outcome.error_code, "policy_refusal")
            child = int((ctx.workdir / 'policy-child.pid').read_text())
            reaped = time.monotonic() + 60  # A loaded machine takes longer than 1 s (or 10 s) to reap it.
            while process_identity(child) is not None and time.monotonic() < reaped:
                threading.Event().wait(0.01)
            self.assertIsNone(process_identity(child))
            self.assertIsNone(other.poll())
        finally:
            other.terminate()
            other.wait(timeout=5)
