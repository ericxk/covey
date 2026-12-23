"""An ACP agent's process and its JSON-RPC over stdio (Connection): one request answered at a time, the agent's own
requests and notifications handed to the caller in between, nothing replayed.

ACP (Agent Client Protocol v1) is newline-delimited JSON-RPC 2.0 on the agent's stdin and stdout. The caller sends a
request (``request``) and ``wait``s for its answer; every row the agent sends meanwhile (a ``session/update`` notification,
a ``session/request_permission`` request) goes to ``on_message`` in the order it came, and the caller answers a request
with ``reply``. A request sent from another thread while one is waited for (a supplement, ``_session/steering``) names a
queue its answer goes to (``request(..., answer=)``), handed over by the waiting thread as it reads. ``tick`` runs between rows and at least every ``POLL`` seconds, so a stop or a timeout is seen while the
agent is silent. Stdout lines that are no JSON object are counted (``invalid``) and dropped; stderr is read on a thread and
its last lines kept for a failure no answer explains.
"""
from __future__ import annotations

import contextlib
import queue
import re
from pathlib import Path

from covey.backends.acp import errors, offer as offers
from covey.core import home, local_paths
from covey.core.failure import said_of
from covey.core.process_env import child_process_env
from covey.core.state import ensure_private_dir
from covey.core.stdio_process import JsonRpcProcess

POLL = 0.2
STDERR_KEPT = 30
STDERR_CHARS = 300
PROTOCOL = 1
CLIENT = {"name": "covey", "title": "Covey", "version": "1"}


class AcpError(Exception):
    """The agent answered a request with an error, or the connection ended: ``code`` is the JSON-RPC error code (None when
    there was no answer), ``data`` what it attached."""

    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class Closed(AcpError):
    """The agent's stdout ended before the answer came."""


class Connection(JsonRpcProcess):
    """The agent's process (core/stdio_process.py JsonRpcProcess): every row it sends queued in ``rows`` for ``wait``, its
    stderr's last lines (but those ``ignore`` matches) kept for ``said``."""
    STDERR_KEPT = STDERR_KEPT

    def __init__(self, argv, *, cwd, env, ctx=None, ignore=()):
        self.open(argv, cwd=cwd, env=env, ctx=ctx)
        self.rows = queue.Queue()
        self.answers = {}  # id -> the queue the answer of a request sent beside the waited one goes to
        self.ignore = [re.compile(each) for each in ignore]
        self.start()

    def received(self, row):
        self.rows.put(row)

    def ended(self):
        self.rows.put(None)
        for rid in list(self.answers):  # No answer comes any more: a request sent beside the waited one is not waited for.
            waiting = self.answers.pop(rid, None)
            if waiting is not None:
                waiting.put(None)

    def keep_stderr(self, line):
        line = line.strip()
        if line and not any(each.search(line) for each in self.ignore):
            return line[:STDERR_CHARS]
        return None

    def write_failed(self):
        return Closed("ACP agent 的输入已关闭")

    def request(self, method, params=None, *, answer=None) -> int:
        """Send a request; its id, for ``wait`` (or, with ``answer``, the queue its answer row is put in)."""
        rid = self.next_id()
        if answer is not None:
            self.answers[rid] = answer
        try:
            self.send(self.row(id=rid, method=method, params=params or {}))
        except Exception:
            self.answers.pop(rid, None)
            raise
        return rid

    def wait(self, rid, on_message, tick=None):
        """The result of request ``rid``; ``AcpError`` for its error answer, ``Closed`` when the agent's output ends first."""
        while True:
            try:
                row = self.rows.get(timeout=POLL)
            except queue.Empty:
                row = False
            if row is None:
                raise Closed("ACP agent 的输出已结束")
            if row is not False:
                if row.get("method"):
                    on_message(row)
                elif row.get("id") == rid:
                    error = row.get("error")
                    if isinstance(error, dict):
                        raise AcpError(str(error.get("message") or "ACP agent 返回错误"), error.get("code"), error.get("data"))
                    result = row.get("result")
                    return result if isinstance(result, dict) else {}
                elif row.get("id") in self.answers:
                    self.answers.pop(row["id"]).put(row)
            if tick is not None:
                tick()

    def said(self) -> str:
        """The agent's last stderr lines, for a failure no answer explains."""
        return " | ".join(list(self.stderr_tail)[-5:])

    def close(self, grace: float = 3.0) -> bool:
        """End the process: its input closed, ``grace`` seconds to leave by itself, then its whole group stopped and anything a
        command of it left in the group killed. Whether the process is gone."""
        gone = self.end(grace)
        self.join_readers()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
        return gone


def session_of(agent, pointer):
    """The agent's own session id in ``pointer`` when it is this agent's, else ''."""
    head, _, rest = str(pointer or "").partition(":")
    return rest if head == agent.name else ""


def agent_env(agent, ctx):
    """Build the subprocess environment for an ACP agent."""
    agent_vars = dict(agent.env)
    tmp_text = agent_vars.get("TMPDIR", "")
    for raw_dir in getattr(agent, "plugin_dirs", ()):
        if raw_dir:
            if tmp_text and raw_dir == tmp_text:
                local_paths.prepare_plugin_tmp_dir(Path(raw_dir), probe_write=False)
            else:
                ensure_private_dir(Path(raw_dir))
    return {**child_process_env(ctx.workdir), **home.env(ctx), **agent_vars}


def _normalize_reasoning_levels(raw) -> list[dict]:
    """Normalize reasoning levels from strings or ``{"effort": ...}`` objects into catalog rows."""
    levels: list[str] = []
    if not isinstance(raw, (list, tuple)):
        return []
    for item in raw:
        effort = item.get("effort") if isinstance(item, dict) else item
        if isinstance(effort, str):
            cleaned = effort.strip()
            if cleaned and cleaned not in levels:
                levels.append(cleaned)
    return [{"effort": level} for level in levels]


def model_entry(display_name: str, levels=(), default_level: str = "") -> dict:
    """Build a normalized per-model metadata entry with optional reasoning levels."""
    normalized = _normalize_reasoning_levels(levels)
    allowed = {row["effort"] for row in normalized}
    cleaned_default = str(default_level).strip() if isinstance(default_level, str) else ""
    return {
        "display_name": display_name,
        "supported_reasoning_levels": normalized,
        "default_reasoning_level": cleaned_default if cleaned_default in allowed else "",
    }


def _select_option_values(option: dict) -> list[tuple[str, str]]:
    """Flatten a configOption's ``options`` (including option groups) into ``(value, name)`` pairs."""
    raw_options = option.get("options")
    if not isinstance(raw_options, list):
        return []
    pairs: list[tuple[str, str]] = []
    for row in raw_options:
        rows = row.get("options") if isinstance(row, dict) and isinstance(row.get("options"), list) else [row]
        for each in rows:
            if isinstance(each, dict) and isinstance(each.get("value"), str) and each["value"]:
                label = each["name"] if isinstance(each.get("name"), str) and each["name"] else each["value"]
                pairs.append((each["value"], label))
    return pairs


def thought_level_of(result) -> tuple[str, list[str], str]:
    """``(config_id, levels, current_value)`` for the ``thought_level`` configOption in a session answer."""
    if not isinstance(result, dict):
        return "", [], ""
    for option in result.get("configOptions") or ():
        if not isinstance(option, dict) or option.get("category") != "thought_level":
            continue
        opt_id = option["id"] if isinstance(option.get("id"), str) and option["id"] else "thought_level"
        levels: list[str] = []
        for value, _label in _select_option_values(option):
            if value not in levels:
                levels.append(value)
        raw_cur = option.get("currentValue")
        current = raw_cur.strip() if isinstance(raw_cur, str) else ""
        if current and not levels:
            levels.append(current)
        return opt_id, levels, current
    return "", [], ""


def models_of(result):
    """(id -> model metadata dict, current id) of what ``session/new`` or ``session/load`` said of the models and
    optional ``thought_level`` config option: the ``models`` state, else the config option of category ``model``."""
    _opt_id, thought_levels, thought_default = thought_level_of(result)
    state = result.get("models") if isinstance(result, dict) else None
    if isinstance(state, dict) and isinstance(state.get("availableModels"), list):
        found = {}
        for row in state["availableModels"]:
            if isinstance(row, dict) and isinstance(row.get("modelId"), str) and row["modelId"]:
                name = row["name"] if isinstance(row.get("name"), str) and row["name"] else row["modelId"]
                row_levels = row.get("supported_reasoning_levels") if "supported_reasoning_levels" in row else thought_levels
                row_default = row.get("default_reasoning_level") if "default_reasoning_level" in row else thought_default
                found[row["modelId"]] = model_entry(name, row_levels, row_default)
        return found, str(state.get("currentModelId") or "")
    for option in (result.get("configOptions") if isinstance(result, dict) else None) or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("options"), list):
            found = {
                value: model_entry(label, thought_levels, thought_default)
                for value, label in _select_option_values(option)
            }
            return found, str(option.get("currentValue") or "")
    return {}, ""


def model_option(result):
    """The id of the model config option of a session, '' when it has none."""
    for option in (result.get("configOptions") if isinstance(result, dict) else None) or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("id"), str):
            return option["id"]
    return ""


class Session:
    """One agent process with its connection, what it offered (``offer``) and the session on it."""

    def __init__(self, agent, ctx, argv, env, cwd, on_message=None, tick=None):
        self.agent, self.ctx, self.argv, self.env, self.cwd = agent, ctx, argv, env, cwd
        self.on_message, self.tick = on_message or (lambda row: None), tick
        self.conn = None
        self.caps = {}
        self.offer = offers.Offer()
        self.methods = []

    def call(self, method, params=None):
        return self.conn.wait(self.conn.request(method, params), self.on_message, self.tick)

    def start(self, questions=False):
        """Spawn the agent and ``initialize`` it; ``questions``: declare form questions (backends/acp/offer.py)."""
        self.conn = Connection(self.argv, cwd=str(self.cwd), env=self.env, ctx=self.ctx, ignore=self.agent.stderr_ignore)
        result = self.call("initialize", {"protocolVersion": PROTOCOL,
                                          "clientCapabilities": offers.client_capabilities(questions=questions),
                                          "clientInfo": CLIENT})
        if result.get("protocolVersion") != PROTOCOL:
            raise AcpError(f"ACP agent 的协议版本是 {result.get('protocolVersion')}，Covey 只接 {PROTOCOL}")
        self.caps = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        self.offer = offers.Offer.of(result)
        self.methods = [m["id"] for m in result.get("authMethods") or () if isinstance(m, dict) and isinstance(m.get("id"), str)]

    def authed(self, method, params):
        """``method`` answered; an agent that asks for authentication (-32000) gets ``authenticate`` once, then it again."""
        try:
            return self.call(method, params)
        except AcpError as exc:
            chosen = self.agent.auth_method or (self.methods[0] if self.methods else "")
            if exc.code != errors.AUTH_REQUIRED or not chosen:
                raise
        self.call("authenticate", {"methodId": chosen})
        return self.call(method, params)

    def ruled(self, method, params):
        """``authed`` with the turn's rules as the session's system prompt (``self.rules``) when the agent offered it; an
        agent that cannot apply it (-32602) is asked again without, and the rules go in the prompt (``rules_in_prompt``)."""
        if self.rules and self.offer.system_prompt and not self.rules_in_prompt:
            try:
                return self.authed(method, {**params, "systemPrompt": {"mode": "append",
                                                                        "content": [{"type": "text", "text": self.rules}]}})
            except AcpError as exc:
                if exc.code != errors.INVALID_PARAMS:
                    raise
        self.rules_in_prompt = bool(self.rules)
        return self.authed(method, params)

    def opened(self, pointer, *, rules="", mcp=(), fork="", meta=None):
        """The session: a fork of ``fork`` (a pointer of this agent's session, a fork's first turn) when the agent offers
        ``session/fork``; else the agent's own id in ``pointer`` resumed (``session/resume``, no history replayed) or loaded
        when it can; else ``session/new``."""
        self.note, self.rules, self.rules_in_prompt = "", rules, False
        base = {"cwd": str(self.cwd), "mcpServers": list(mcp), **({"_meta": meta} if meta else {})}
        source = session_of(self.agent, fork) if fork and not pointer else ""
        if source and self.offer.fork:
            try:
                result = self.ruled("session/fork", {**base, "sessionId": source})
                if isinstance(result.get("sessionId"), str) and result["sessionId"]:
                    self.session_id = result["sessionId"]
                    return result
                self.note = "分叉没有拿到新会话，已开新会话，原会话的对话没有带过来"
            except AcpError as exc:
                if exc.code is None:
                    raise
                self.note = f"分叉失败（{said_of(errors.words_of(exc)) or 'session/fork 被拒绝'}），已开新会话，原会话的对话没有带过来"
        elif source:
            self.note = "这个 ACP agent 不支持分叉会话（没有 session/fork），已开新会话，原会话的对话没有带过来"
        wanted = session_of(self.agent, pointer) if pointer else ""
        way = "session/resume" if self.offer.resume else "session/load" if self.caps.get("loadSession") else ""
        if wanted and way:
            self.loading = way == "session/load"
            try:
                result = self.ruled(way, {**base, "sessionId": wanted})
                self.session_id = wanted
                return result
            except AcpError as exc:
                if exc.code is None:
                    raise
                words = errors.words_of(exc)
                if errors.lost(self.agent, exc.code, *errors.parts(exc)):
                    self.note = "ACP agent 说原来的会话已经找不到了，已开新会话，之前的对话没有带过来"
                else:
                    self.note = f"续接失败（{said_of(words) or way + ' 被拒绝'}），已开新会话，之前的对话没有带过来"
            finally:
                self.loading = False
        elif wanted:
            self.note = "这个 ACP agent 不支持续接会话（没有 loadSession 或 session/resume），已开新会话，之前的对话没有带过来"
        elif pointer:
            self.note = "话题原来的会话属于别的 agent，已在这个 agent 上开新会话，之前的对话没有带过来"
        return self.fresh(base)

    def fresh(self, base=None):
        """``session/new``: the answer, its id in ``session_id``."""
        result = self.ruled("session/new", base or {"cwd": str(self.cwd), "mcpServers": []})
        self.session_id = result.get("sessionId") if isinstance(result.get("sessionId"), str) else ""
        if not self.session_id:
            raise AcpError("session/new 没有返回 sessionId")
        return result

    loading = False
    session_id = ""
    note = ""
    rules = ""
    rules_in_prompt = False

    def choose_model(self, result, model, effort=""):
        """Have the session on ``model`` (the agent's own id) and optional ``effort`` (``thought_level`` config option)."""
        available, current = models_of(result)
        changed = False
        latest = result
        if model and available and model != current:
            if model not in available:
                raise ValueError(f"{self.agent.title} 的会话里没有模型 {model}")
            option = model_option(result)
            try:
                if option:
                    updated = self.call("session/set_config_option",
                                        {"sessionId": self.session_id, "configId": option, "value": model})
                else:
                    updated = self.call("session/set_model", {"sessionId": self.session_id, "modelId": model})
                if isinstance(updated, dict) and isinstance(updated.get("configOptions"), list):
                    latest = updated
            except AcpError as exc:
                if exc.code is None:
                    raise
                raise ValueError(f"{self.agent.title} 不接受换到模型 {model}：{said_of(exc)}") from None
            changed = True

        cleaned_effort = str(effort or "").strip()
        if cleaned_effort:
            opt_id, levels, current_level = thought_level_of(latest)
            if not opt_id and latest is not result:
                opt_id, levels, current_level = thought_level_of(result)
            if opt_id and levels and cleaned_effort not in levels:
                raise ValueError(f"{self.agent.title} 的会话不支持思考强度 {cleaned_effort}")
            if not opt_id or cleaned_effort != current_level:
                target_id = opt_id or "thought_level"
                try:
                    self.call("session/set_config_option",
                              {"sessionId": self.session_id, "configId": target_id, "value": cleaned_effort})
                except AcpError as exc:
                    if exc.code is None:
                        raise
                    raise ValueError(f"{self.agent.title} 不接受思考强度 {cleaned_effort}：{said_of(exc)}") from None
                changed = True
        return changed
