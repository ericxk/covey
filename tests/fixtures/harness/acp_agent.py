"""A scripted ACP agent (JSON-RPC over stdio): records the requests it gets (FAKE_ACP_RECORD, one JSON line each), then
answers by FAKE_ACP_SCENARIO. FAKE_ACP_LOAD=0: no loadSession; FAKE_ACP_MODELS=config|none|models (default models)."""
import json, os, sys, time

SCENARIO = os.environ.get("FAKE_ACP_SCENARIO", "ok")
RECORD = os.environ.get("FAKE_ACP_RECORD")
TEXT = os.environ.get("FAKE_ACP_TEXT", "完成：FAKE-ANSWER")
SESSION = "sess-fake-1"
AUTHED = False


def out(row):
    print(json.dumps(row, ensure_ascii=False), flush=True)


def note(update):
    out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": SESSION, "update": update}})


def text(chunk, kind="agent_message_chunk"):
    note({"sessionUpdate": kind, "content": {"type": "text", "text": chunk}})


def record(row):
    if RECORD:
        with open(RECORD, "a") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def recv():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    row = json.loads(line)
    record(row)
    return row


def models():
    kind = os.environ.get("FAKE_ACP_MODELS", "models")
    if kind == "models":
        return {"models": {"currentModelId": "m-a", "availableModels": [
            {"modelId": "m-a", "name": "Model A"}, {"modelId": "m-b[fast=true]", "name": "Model B"},
            {"modelId": "m-b[fast=false]", "name": "Model B"}]}}
    if kind == "config":
        return {"configOptions": [{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": "c-a",
                                   "options": [{"value": "c-a", "name": "Config A"}, {"value": "c-b", "name": "Config B"}]}]}
    return {}


def ask_permission(kind, title, call="call-1"):
    out({"jsonrpc": "2.0", "id": 100, "method": "session/request_permission", "params": {
        "sessionId": SESSION, "toolCall": {"toolCallId": call, "title": title, "kind": kind, "status": "pending"},
        "options": [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "allow-always", "name": "Allow always", "kind": "allow_always"},
                    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]}})
    while True:
        row = recv()
        if row.get("id") == 100 and "method" not in row:
            return row["result"]["outcome"]


def prompt(row):
    rid = row["id"]
    sys.stderr.write("NOISE: starting\nreal warning\n")
    sys.stderr.flush()
    if SCENARIO == "exit":
        sys.stderr.write("Please log in first\n")
        sys.stderr.flush()
        sys.exit(3)
    if SCENARIO == "error":
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "429 Too Many Requests: rate limit"}})
        return
    if SCENARIO == "garbage":
        print("not json at all", flush=True)
    text("PRIVATE THOUGHT", "agent_thought_chunk")
    if SCENARIO in ("cancel", "hang-cancel"):
        text("正在做")
        while True:
            message = recv()
            if message.get("method") == "session/cancel":
                if SCENARIO == "hang-cancel":
                    time.sleep(60)
                out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
                return
    if SCENARIO == "empty":
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "error-text":
        text("Error: RetriableError: [internal] HTTP/2 keepalive ping timed out")
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if SCENARIO == "refusal":
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "refusal"}})
        return
    text("先看一下目录")
    note({"sessionUpdate": "plan", "entries": [{"content": "列目录", "priority": "high", "status": "in_progress"},
                                                {"content": "回答", "priority": "low", "status": "pending"}]})
    note({"sessionUpdate": "tool_call", "toolCallId": "call-1\nsub", "title": "Terminal", "kind": "execute", "status": "pending",
          "rawInput": {}})
    outcome = ask_permission("execute" if SCENARIO != "permission-read" else "read", "`ls`", "call-1\nsub")
    chosen = outcome.get("optionId") or outcome.get("outcome")
    note({"sessionUpdate": "tool_call_update", "toolCallId": "call-1\nsub", "title": "`ls`", "rawInput": {"command": "ls"}})
    note({"sessionUpdate": "tool_call_update", "toolCallId": "call-1\nsub",
          "status": "completed" if chosen == "allow-once" else "failed"})
    note({"sessionUpdate": "usage_update", "used": 1234, "size": 200000})
    for part in (TEXT[:3], TEXT[3:]):
        text(part)
    text(f" [permission={chosen}]")
    if SCENARIO == "exit-after-text":  # The whole answer is out, then the process dies before the prompt is answered.
        sys.exit(3)
    out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn", "usage": {
        "inputTokens": 100, "outputTokens": 7, "cachedReadTokens": 90, "totalTokens": 197}}})


while True:
    row = recv()
    method, rid = row.get("method"), row.get("id")
    if method == "initialize":
        out({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1 if SCENARIO != "version" else 2, "agentCapabilities": {
            "loadSession": os.environ.get("FAKE_ACP_LOAD", "1") == "1"}, "authMethods": [{"id": "fake_login", "name": "Login"}]}})
    elif method == "authenticate":
        AUTHED = True
        out({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method in ("session/new", "session/load"):
        if SCENARIO == "hang-new":
            time.sleep(60)
        if SCENARIO == "auth" and not AUTHED:
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": "Authentication required"}})
        elif method == "session/load" and SCENARIO == "load-fails":
            out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Session not found"}})
        elif method == "session/new" and SCENARIO == "no-session-id":
            out({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            if method == "session/load":
                text("OLD HISTORY", "agent_message_chunk")
            out({"jsonrpc": "2.0", "id": rid, "result": {**({"sessionId": SESSION} if method == "session/new" else {}), **models()}})
    elif method in ("session/set_model", "session/set_config_option"):
        out({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "session/prompt":
        prompt(row)
    elif rid is not None:
        out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown method"}})
