"""The five model CLIs as one scripted program: ``scripted_cli.py <claude|codex|dsh|agy|acp> <world> <the CLI's own arguments>``.
No model and no network. tests/support/real_bridge.py puts a wrapper of it on PATH under each CLI's name.

It speaks each CLI's wire protocol just far enough for one turn. What a turn does is in ``<world>/rules.json``, a list of
rules; the first whose ``match`` is in the prompt is used, the last one has none:

- ``run``: commands the model runs, one after another, in the turn's own environment (``covey checkpoint ...``);
- ``checkpoint``: what it writes itself into the checkpoint file its prompt names, without the command;
- ``hang``: the turn then goes on until it is stopped;
- ``text``: its answer; '' ends the turn cleanly with no text at all.

Each turn is one line of ``<world>/turns.jsonl`` once its commands have run: the CLI, its arguments, the prompt and what
each command answered.
"""
import json
import os
import subprocess
import sys
import time

KIND, WORLD, ARGS = sys.argv[1], sys.argv[2], sys.argv[3:]
UUID = "%08x-1111-4111-8111-%012x" % (os.getpid(), time.time_ns() & 0xFFFFFFFFFFFF)  # A session of its own per process.


def emit(row):
    sys.stdout.write(json.dumps(row, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def flag(name, default=""):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else default


def act(prompt):
    """Do what the first matching rule says; the turn's answer."""
    with open(os.path.join(WORLD, "rules.json"), encoding="utf-8") as handle:
        rule = next(rule for rule in json.load(handle) if rule.get("match", "") in prompt)
    ran = []
    for argv in rule.get("run", ()):
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        ran.append({"argv": argv, "code": done.returncode, "out": done.stdout, "err": done.stderr})
    if "checkpoint" in rule:
        with open(prompt.split("本任务检查点文件：")[1].split("\n")[0].strip(), "w", encoding="utf-8") as handle:
            json.dump(rule["checkpoint"], handle, ensure_ascii=False)
    row = {"cli": KIND, "args": ARGS, "prompt": prompt, "ran": ran, "pid": os.getpid()}
    with open(os.path.join(WORLD, "turns.jsonl"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    if rule.get("hang"):
        time.sleep(120)
    return rule.get("text", "")


def claude():
    if ARGS[:2] == ["auth", "status"]:
        return emit({"loggedIn": True})
    sid = flag("--resume") or flag("--session-id") or UUID
    for number, line in enumerate(sys.stdin):
        row = json.loads(line)
        if row["type"] == "control_request":
            emit({"type": "control_response", "response": {"subtype": "success", "request_id": row["request_id"], "response": {
                "claude_code_version": "2.1.300", "models": [
                    {"value": name, "displayName": name.title(), "supportsEffort": True, "supportedEffortLevels": ["high", "max"]}
                    for name in ("model-a", "model-b")]}}})
        elif row["type"] == "user":
            content = row["message"]["content"]
            prompt = content if isinstance(content, str) else "\n".join(str(part.get("text", "")) for part in content)
            emit({"type": "system", "subtype": "init", "session_id": sid})
            emit({**row, "session_id": sid, "isReplay": True})
            emit({"type": "system", "subtype": "session_state_changed", "session_id": sid, "state": "running"})
            text = act(prompt)
            if text:
                emit({"type": "assistant", "session_id": sid, "uuid": f"a{number}", "message": {
                    "id": f"a{number}", "content": [{"type": "text", "text": text}]}})
            emit({"type": "result", "session_id": sid, "uuid": f"r{number}", "subtype": "success", "is_error": False,
                  "result": text, "terminal_reason": "completed"})
            emit({"type": "system", "subtype": "session_state_changed", "session_id": sid, "state": "idle"})


def codex():
    if ARGS[:1] == ["--version"]:
        return print("codex-cli 0.150.0")
    thread, turn = UUID, UUID.replace("-1111-", "-2222-", 1)
    for line in sys.stdin:
        row = json.loads(line)
        method, rid, params = row.get("method"), row.get("id"), row.get("params") or {}
        if method in ("thread/start", "thread/resume"):
            thread = params.get("threadId") or thread
            emit({"id": rid, "result": {"thread": {"id": thread}}})
        elif method == "turn/start":
            emit({"id": rid, "result": {"turn": {"id": turn}}})
            emit({"method": "turn/started", "params": {"threadId": thread, "turn": {"id": turn}}})
            text = act("\n".join(str(part.get("text", "")) for part in params.get("input", ())))
            items = [{"type": "agentMessage", "id": "a1", "text": text, "phase": "final_answer"}] if text else []
            emit({"method": "turn/completed", "params": {"threadId": thread, "turn": {
                "id": turn, "status": "completed", "error": None, "itemsView": "full", "items": items}}})
        elif method == "thread/read":
            emit({"id": rid, "result": {"thread": {"id": thread, "turns": []}}})
        elif method == "model/list":  # The list the Bridge reads is the file Codex leaves in its home.
            home = os.environ.get("CODEX_HOME") or os.path.join(os.environ["HOME"], ".codex")
            os.makedirs(home, exist_ok=True)
            with open(os.path.join(home, "models_cache.json"), "w", encoding="utf-8") as handle:
                json.dump({"client_version": "0.150.0", "models": [{
                    "slug": "gpt-a", "display_name": "GPT A", "visibility": "list", "default_reasoning_level": "high",
                    "supported_reasoning_levels": [{"effort": "high"}]}]}, handle)
            emit({"id": rid, "result": {"data": []}})
        elif rid is not None:
            emit({"id": rid, "result": {}})


def dsh():
    sid = flag("--session-id") or "session-" + UUID
    prompt = sys.stdin.read()
    emit({"type": "session", "sessionId": sid, "cwd": os.getcwd()})
    emit({"type": "status", "phase": "turn_start", "turn": 1})
    emit({"type": "status", "phase": "step_start", "turn": 1, "step": 1})
    text = act(prompt)
    if text:
        emit({"type": "text", "text": text})
    emit({"type": "status", "phase": "step_end", "turn": 1, "step": 1, "usage": {"inputTokens": 1, "outputTokens": 1}})
    emit({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}})
    emit({"type": "final", "text": text})


def agy():
    if ARGS[:1] == ["models"]:
        return print("gemini-3.8-pro-high\tGemini 3.8 Pro (High)")
    sid = flag("--conversation") or UUID
    usage = {"input_tokens": 1, "output_tokens": 1, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 2}

    def step(index, state, kind, **fields):
        emit({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": index, "state": state,
                                                      "step_type": kind, **fields}})

    prompt = "\n".join(str(json.loads(line).get("message", {}).get("content", "")) for line in sys.stdin if line.strip())
    emit({"event": "init", "conversation_id": sid, "init": {"cwd": os.getcwd(), "tools": ["run_command"]}})
    step(1, "DONE", "user_input")
    text = act(prompt)
    if text:
        step(2, "ACTIVE", "agent_response", text_delta=text)
    step(2, "DONE", "agent_response", text_delta="\n" if text else "", duration_seconds=0.1, usage=usage)
    emit({"event": "result", "result": {"conversation_id": sid, "status": "SUCCESS", "response": text + "\n" if text else "",
                                        "duration_seconds": 0.1, "num_turns": 1, "usage": usage}})


def acp():
    session = "sess-" + UUID
    for line in sys.stdin:
        row = json.loads(line)
        method, rid, params = row.get("method"), row.get("id"), row.get("params") or {}
        result = {}
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}, "authMethods": []}
        elif method in ("session/new", "session/load"):
            session = params.get("sessionId") or session
            result = {"sessionId": session, "models": {"currentModelId": "m-a", "availableModels": [
                {"modelId": "m-a", "name": "Model A"}]}}
        elif method == "session/prompt":
            text = act("\n".join(str(part.get("text", "")) for part in params.get("prompt", ())))
            if text:
                emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
            result = {"stopReason": "end_turn"}
        if rid is not None:
            emit({"jsonrpc": "2.0", "id": rid, "result": result})


{"claude": claude, "codex": codex, "dsh": dsh, "agy": agy, "acp": acp}[KIND]()
