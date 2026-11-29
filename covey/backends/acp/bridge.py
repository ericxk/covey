"""The ACP Harness: any coding agent that speaks Agent Client Protocol v1 (Cursor CLI, Gemini CLI, Qwen Code ...), each a
provider of it (core/acp_agents.py, harnesses.json ``acp_agents``).

One turn is one agent process: ``initialize``, ``session/new`` or ``session/load`` (the topic's native session, when the
agent can load one; else a new session and a note saying so), the model chosen on the session, ``session/prompt``, and the
agent's ``session/update`` notifications read until the prompt is answered. The agent's ``session/request_permission`` is
answered at once by the turn's permission (全自动 approves every request, 默认 only reading and searching); a stop is
``session/cancel``. Questions go through the checkpoint file as on dsh and Antigravity; the agent takes no supplement into
a running turn, and the butler and a project's lead do not run on it (no Bridge tools, no read-only hold: first phase).
The session pointer reads ``<agent>:<session id>``, so a topic switched to another agent starts a new session there.
"""
from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import time
from pathlib import Path

from covey.backends.acp import client, errors
from covey.backends.acp.events import AcpEventAdapter
from covey.core import acp_agents, env as cenv, home
from covey.core.failure import said_of
from covey.core.harness import BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec, JobCancelled
from covey.core.paths import data_home
from covey.core.process_env import child_process_env
from covey.core.reply_state import ReplyState
from covey.core.result import MAX_REPLY_BYTES
from covey.core.state import ensure_private_dir, read_json, write_json

SESSION_RE = re.compile(r"[a-z][a-z0-9-]{0,30}:[^\s]{1,200}")
NO_AGENT = "没有配置 ACP agent（harnesses.json 的 acp_agents），ACP Harness 不可用"
PROTOCOL = 1
CLIENT = {"name": "covey", "title": "Covey", "version": "1"}
CANCEL_GRACE = 8  # Seconds the agent has to answer its prompt after a stop before its process group is stopped.
CATALOG_FRESH = 3600  # Seconds a probe's models are used without asking the agent again.
PROBE_SECONDS = 60
# A reply that is an error the agent printed as its words (Cursor's "Error: RetriableError: ..." ends a turn with end_turn).
ERROR_REPLY = re.compile(r"\A\s*Error:\s+(?:[A-Za-z]+Error\b|\[internal\])")
# What the default permission lets through: reading and searching, never a change or a command.
SAFE_KINDS = frozenset({"read", "search", "think", "fetch"})


def native_home() -> Path:
    return data_home() / "acp"


ACP_SPEC = HarnessSpec(
    name="acp", title="ACP", prompt_agent_name="ACP agent", idempotency_prefix="acp-lark", env_prefix="COVEY_ACP",
    state_dir_name="acp-lark-bridge", session_filename="acp_session_id", session_pattern=SESSION_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None, native_default_model=False)  # The Codex Harness's profile.


class AcpSessionStore:
    def sessions_dir(self, workdir):
        return native_home()  # The sessions are each agent's own, wherever it keeps them.

    def transcript(self, workdir, session_id):
        return None


def session_ref(agent, session_id):
    """The pointer text of agent ``agent``'s session ``session_id``."""
    return f"{agent.name}:{session_id}"


def session_of(agent, pointer):
    """The agent's own session id in ``pointer`` when it is this agent's, else ''."""
    head, _, rest = str(pointer or "").partition(":")
    return rest if head == agent.name else ""


# --- models -------------------------------------------------------------------------------------------------------


def models_of(result):
    """(id -> name, current id) of what ``session/new`` or ``session/load`` said of the models: the ``models`` state, else
    the config option of category ``model``."""
    state = result.get("models")
    if isinstance(state, dict) and isinstance(state.get("availableModels"), list):
        found = {row["modelId"]: str(row.get("name") or row["modelId"]) for row in state["availableModels"]
                 if isinstance(row, dict) and isinstance(row.get("modelId"), str) and row["modelId"]}
        return found, str(state.get("currentModelId") or "")
    for option in result.get("configOptions") or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("options"), list):
            found = {}
            for row in option["options"]:
                rows = row.get("options") if isinstance(row, dict) and isinstance(row.get("options"), list) else [row]  # A group.
                for each in rows:
                    if isinstance(each, dict) and isinstance(each.get("value"), str) and each["value"]:
                        found[each["value"]] = str(each.get("name") or each["value"])
            return found, str(option.get("currentValue") or "")
    return {}, ""


def model_option(result):
    """The id of the model config option of a session, '' when it has none."""
    for option in result.get("configOptions") or ():
        if isinstance(option, dict) and option.get("category") == "model" and isinstance(option.get("id"), str):
            return option["id"]
    return ""


def listed(text):
    """id -> name of a models command's output: a JSON list or object, else one id a line (the words after the id are its name)."""
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, list):
        return {each: each for each in value if isinstance(each, str) and each}
    if isinstance(value, dict):
        return {k: str(v or k) for k, v in value.items() if isinstance(k, str) and k}
    found = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if parts and not parts[0].startswith(("#", "-")):
            found[parts[0]] = parts[1].strip(" -") if len(parts) > 1 else parts[0]
    return found


def agent_env(agent, ctx):
    return {**child_process_env(ctx.workdir), **home.env(ctx), **dict(agent.env)}


def catalog_path(ctx, agent):
    return ctx.state_dir / "acp-models" / f"{agent.name}.json"


def read_catalog(ctx, agent):
    """The models a probe of ``agent`` saved: (id -> name, saved at); ({}, 0) for none."""
    try:
        saved = read_json(catalog_path(ctx, agent))
        models = {k: str(v) for k, v in saved["models"].items() if isinstance(k, str) and k}
        return models, float(saved["updated_at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, 0.0


def probe(agent, ctx):
    """The models of ``agent`` (id -> name): its ``models``, else its ``models_command``'s output, else what a session of its
    own process says (``session/new`` in a directory of the state's). Raises ValueError when there are none."""
    if agent.models:
        return dict(agent.models)
    env = agent_env(agent, ctx)
    if agent.models_command:
        try:
            done = subprocess.run(list(agent.models_command), capture_output=True, text=True, timeout=PROBE_SECONDS, env=env,
                                  cwd=str(ctx.workdir), check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{agent.title} 的模型列表命令没有跑成（{type(exc).__name__}）") from None
        found = listed(done.stdout) if done.returncode == 0 else {}
        if not found:
            raise ValueError(f"{agent.title} 的模型列表命令没有给出模型")
        return found
    where = ctx.state_dir / "tmp" / "acp-probe"
    ensure_private_dir(where)
    deadline = time.monotonic() + PROBE_SECONDS

    def tick():
        if time.monotonic() > deadline:
            raise client.AcpError("等了太久没有回应")

    session = Session(agent, ctx, agent.argv(auto=False), env, where, tick=tick)
    try:
        session.start()
        found, _ = models_of(session.opened(None))
    except (client.AcpError, OSError) as exc:
        raise ValueError(f"{agent.title} 没有给出模型：{said_of(exc) or type(exc).__name__}") from None
    finally:
        if session.conn is not None:
            session.conn.close()
    if not found:
        raise ValueError(f"{agent.title} 的会话里没有模型列表（给它配 models 或 models_command）")
    return found


# --- one turn -----------------------------------------------------------------------------------------------------


def permission_outcome(options, auto, kind, title):
    """(the answer to a session/request_permission, whether it refuses): ``auto`` approves with the option that allows once
    (else always); the default permission does for ``SAFE_KINDS`` and refuses the rest; with no option to say it, the
    request is cancelled."""
    def pick(*kinds):
        return next((o["optionId"] for want in kinds for o in options
                     if isinstance(o, dict) and o.get("kind") == want and isinstance(o.get("optionId"), str)), "")
    allow = auto or kind in SAFE_KINDS
    chosen = pick("allow_once", "allow_always") if allow else pick("reject_once", "reject_always")
    if chosen:
        return {"outcome": {"outcome": "selected", "optionId": chosen}}, not allow
    return {"outcome": {"outcome": "cancelled"}}, not allow


class Session:
    """One agent process with its connection and the session on it."""

    def __init__(self, agent, ctx, argv, env, cwd, on_message=None, tick=None):
        self.agent, self.ctx, self.argv, self.env, self.cwd = agent, ctx, argv, env, cwd
        self.on_message, self.tick = on_message or (lambda row: None), tick
        self.conn = None
        self.caps = {}
        self.methods = []

    def call(self, method, params=None):
        return self.conn.wait(self.conn.request(method, params), self.on_message, self.tick)

    def start(self):
        """Spawn the agent and ``initialize`` it."""
        self.conn = client.Connection(self.argv, cwd=str(self.cwd), env=self.env, ctx=self.ctx, ignore=self.agent.stderr_ignore)
        result = self.call("initialize", {"protocolVersion": PROTOCOL, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}, "clientInfo": CLIENT})
        if result.get("protocolVersion") != PROTOCOL:
            raise client.AcpError(f"ACP agent 的协议版本是 {result.get('protocolVersion')}，Covey 只接 {PROTOCOL}")
        self.caps = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        self.methods = [m["id"] for m in result.get("authMethods") or () if isinstance(m, dict) and isinstance(m.get("id"), str)]

    def authed(self, method, params):
        """``method`` answered; an agent that asks for authentication (-32000) gets ``authenticate`` once, then it again."""
        try:
            return self.call(method, params)
        except client.AcpError as exc:
            chosen = self.agent.auth_method or (self.methods[0] if self.methods else "")
            if exc.code != errors.AUTH_REQUIRED or not chosen:
                raise
        self.call("authenticate", {"methodId": chosen})
        return self.call(method, params)

    def opened(self, pointer):
        """The session: ``session/load`` of the agent's own id in ``pointer`` when it can, else ``session/new``. The answer
        and, as ``self.note``, what was told of a session that could not be continued."""
        self.note = ""
        wanted = session_of(self.agent, pointer) if pointer else ""
        if wanted and self.caps.get("loadSession"):
            self.loading = True  # The agent replays the conversation as updates first: none of it is this turn's.
            try:
                result = self.authed("session/load", {"sessionId": wanted, "cwd": str(self.cwd), "mcpServers": []})
                self.session_id = wanted
                return result
            except client.AcpError as exc:
                if exc.code is None:
                    raise
                self.note = f"续接失败（{said_of(exc) or 'session/load 被拒绝'}），已开新会话，之前的对话没有带过来"
            finally:
                self.loading = False
        elif wanted:
            self.note = "这个 ACP agent 不支持续接会话（没有 loadSession），已开新会话，之前的对话没有带过来"
        elif pointer:
            self.note = "话题原来的会话属于别的 agent，已在这个 agent 上开新会话，之前的对话没有带过来"
        result = self.authed("session/new", {"cwd": str(self.cwd), "mcpServers": []})
        self.session_id = result.get("sessionId") if isinstance(result.get("sessionId"), str) else ""
        if not self.session_id:
            raise client.AcpError("session/new 没有返回 sessionId")
        return result

    loading = False
    session_id = ""
    note = ""

    def choose_model(self, result, model):
        """Have the session on ``model`` (the agent's own id) when it is not: ``session/set_model``, else the model config
        option; a model the session does not offer raises ValueError. Whether the agent was asked."""
        available, current = models_of(result)
        if not model or model == current or not available:
            return False
        if model not in available:
            raise ValueError(f"{self.agent.title} 的会话里没有模型 {model}")
        option = model_option(result)
        try:
            if option:
                self.call("session/set_config_option", {"sessionId": self.session_id, "configId": option, "value": model})
            else:
                self.call("session/set_model", {"sessionId": self.session_id, "modelId": model})
        except client.AcpError as exc:
            if exc.code is None:
                raise
            raise ValueError(f"{self.agent.title} 不接受换到模型 {model}：{said_of(exc)}") from None
        return True


class AcpBackend(BackendRuntime):
    def add_cli_args(self, parser):
        parser.add_argument("--acp-timeout", type=int, default=0)
        parser.add_argument("--model", default="")
        parser.add_argument("--reasoning-effort", default="")
        parser.add_argument("--no-skip-permissions", dest="skip_permissions", action="store_false")

    def build_config(self, args):
        # backend_cmd names the Harness only: each agent's command is its own (acp_agents).
        return BackendConfig(args.model, args.reasoning_effort, args.acp_timeout, ["acp"], args.skip_permissions,
                             {"harness_id": "acp"})

    def capabilities(self, ctx):
        # No questions, steering, images, fork, Bridge tools or read-only hold: what an ACP agent offers beyond them is not used yet.
        return HarnessCapabilities()

    @staticmethod
    def agents():
        found = acp_agents.agents()
        if not found:
            raise ValueError(NO_AGENT)
        return found

    def model_catalog(self, ctx):
        rows = {}
        for agent in acp_agents.agents().values():
            models = dict(agent.models) or read_catalog(ctx, agent)[0]
            rows.update(catalog_rows(agent, models))
        return rows

    def refresh_model_catalog(self, ctx):
        found, why = {}, ""
        for agent in self.agents().values():
            if agent.models:
                models = dict(agent.models)
            else:
                models, saved = read_catalog(ctx, agent)
                if not (models and time.time() - saved < CATALOG_FRESH):  # A failed probe leaves the older answer in use.
                    try:
                        models = probe(agent, ctx)
                        write_json(catalog_path(ctx, agent), {"updated_at": time.time(), "models": models}, ensure_ascii=False)
                    except (ValueError, OSError) as exc:
                        why = why or str(exc)
            found.update(catalog_rows(agent, models))
        if not found:
            raise ValueError(why or "ACP agent 当前没有可用的模型")
        return found

    def normalize_model_settings(self, ctx, model, effort):
        agent, _ = acp_agents.for_model(model)
        if model and agent is None:
            raise ValueError(f"ACP 里没有 {model} 这个 agent 的模型，请选已配置的")
        if not model:
            catalog = self.model_catalog(ctx)
            if not catalog:
                raise ValueError("ACP 的模型目录还没有读到，稍后再试")
            model = next(iter(catalog))
        return model, ""

    def prompt_runtime_note(self, ctx):
        if auto(ctx):
            return "ACP 权限：全自动：agent 的每个权限请求都批准"
        return "ACP 权限：默认：只批准读取和搜索，写文件、执行命令这类请求都会被拒绝"

    def startup_lines(self, ctx):
        return [f"acp agents={', '.join(acp_agents.agents()) or '(none)'} permission={'auto' if ctx.skip_permissions else 'safe'}"]

    def on_startup(self, ctx):
        self.agents()

    def run(self, request):
        request.check_cancelled()
        ctx = request.context
        agent, model = acp_agents.for_model(ctx.model)
        if agent is None:
            raise ValueError(NO_AGENT if not acp_agents.agents() else f"ACP agent 没有配置给这个模型：{ctx.model}")
        return run_turn(request, agent, model)


def auto(ctx, agent=None) -> bool:
    return agent.auto(ctx.skip_permissions) if agent is not None else bool(ctx.skip_permissions)


def catalog_rows(agent, models):
    """The menu's rows of ``agent``'s models; two with the same name are told apart by the parameters in their ids
    (Cursor's ``grok-4.7[fast=true]``)."""
    names = list(models.values())
    rows = {}
    for model, name in models.items():
        shown = f"{name} {model[model.index('['):]}" if names.count(name) > 1 and "[" in model else name
        rows[agent.prefix + model] = {"display_name": shown, "supported_reasoning_levels": [], "default_reasoning_level": ""}
    return rows


class Turn:
    """What one turn has seen: the stop, the clock and the permission, shared by the handlers the session calls."""

    def __init__(self, request, agent, session_getter):
        self.request, self.agent = request, agent
        self.cancel = request.inputs.cancel_event
        self.auto = auto(request.context, agent)
        self.deadline = time.monotonic() + request.context.timeout if request.context.timeout > 0 else None
        self.stopping = None  # None, or "cancelled" / "timeout": why session/cancel was sent.
        self.stopped_at = None
        self.adapter = AcpEventAdapter(lambda kind, data: request.emit(kind, data, None), time.time)
        self.session = session_getter
        self.prompting = False

    def message(self, row):
        """A notification or a request of the agent's."""
        method, params = row.get("method"), row.get("params") if isinstance(row.get("params"), dict) else {}
        conn = self.session().conn
        if method == "session/update":
            update = params.get("update")
            if isinstance(update, dict) and not self.session().loading and params.get("sessionId") == self.session().session_id:
                self.adapter.accept(update)
        elif method == "session/request_permission" and "id" in row:
            call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            if self.stopping:
                answer, refused = {"outcome": {"outcome": "cancelled"}}, True
            else:
                answer, refused = permission_outcome(params.get("options") or [], self.auto, call.get("kind"), call.get("title"))
            conn.reply(row["id"], answer)
            if refused and not self.stopping:
                self.request.emit("progress_note", {"id": "acp-refused-" + str(call.get("toolCallId") or "")[:40],
                                                    "text": "默认权限拒绝了：" + str(call.get("title") or call.get("kind") or "一个请求")[:120],
                                                    "received_at": time.time()}, None)
        elif "id" in row:  # fs/*, terminal/*, anything else: this client declared none.
            conn.reply(row["id"], error=(-32601, f"Covey 没有实现 {method}"))

    def tick(self):
        """Between rows: a stop or a timeout becomes ``session/cancel``; an agent that does not answer it is stopped."""
        now = time.monotonic()
        session = self.session()
        if self.stopping is None:
            why = "cancelled" if self.cancel.is_set() else "timeout" if self.deadline is not None and now > self.deadline else None
            if why is None:
                return
            self.stopping, self.stopped_at = why, now
            if self.prompting and session.session_id:
                try:
                    session.conn.notify("session/cancel", {"sessionId": session.session_id})
                    return
                except client.AcpError:
                    pass
            raise JobCancelled("任务已停止")
        if now - self.stopped_at > CANCEL_GRACE:
            raise JobCancelled("任务已停止")


def run_turn(request, agent, model):
    ctx, pointer = request.context, request.session_id
    state = ReplyState({**ctx.options, "harness_id": "acp", "harness_label": f"{agent.title}（ACP）"}, request.inputs.run_id, request.publish)
    holder = {}
    turn = Turn(request, agent, lambda: holder["session"])
    session = holder["session"] = Session(agent, ctx, agent.argv(model, auto(ctx, agent)), agent_env(agent, ctx), ctx.workdir,
                                          turn.message, turn.tick)
    status, code, text, said, detail = "failed", "root_incomplete", "", "", ""
    stop, usage, identity, sid = None, None, False, None
    try:
        state.invalidate()
        session.start()
        try:
            request.observers.process(session.conn.process)
        except Exception:
            pass
        opened = session.opened(pointer)
        sid = session_ref(agent, session.session_id)
        if request.observers.session:
            try:
                request.observers.session(sid)
            except Exception:
                pass
        if session.note:
            request.emit("progress_note", {"id": "acp-session", "text": session.note, "received_at": time.time()}, None)
        session.choose_model(opened, model)
        turn.prompting = True
        result = session.call("session/prompt", {"sessionId": session.session_id, "prompt": [{"type": "text", "text": request.prompt}]})
        turn.prompting = False
        stop, usage = result.get("stopReason"), result.get("usage")
        text = turn.adapter.final()
        if stop == "cancelled" or turn.stopping:
            status, code = ("timed_out", "timeout") if turn.stopping == "timeout" else ("cancelled", "cancelled")
        elif stop == "end_turn":
            if ERROR_REPLY.match(text):
                status, code, said = "failed", errors.classify(agent, text), text
            elif not text or len(text.encode("utf-8")) > MAX_REPLY_BYTES:
                status, code = "failed", "output_missing"
            else:
                status, code, identity = "completed", "", True
                state.preserve(sid, ("acp-turn", sid, state.run_id), ("final:" + state.run_id,), text)
        else:  # max_tokens, max_turn_requests, refusal: the agent did not finish.
            status, code, detail = "failed", "root_failed", f"{agent.title} 本轮没有做完（stopReason={stop}）"
    except JobCancelled:
        if not state.enabled:
            raise
        status, code = ("timed_out", "timeout") if turn.stopping == "timeout" else ("cancelled", "cancelled")
    except client.Closed:  # The agent's output ended before the answer: its last stderr words tell why, else it just exited.
        said = session.conn.said() if session.conn else ""
        guess = errors.classify(agent, said, None, said) if said else "root_failed"
        status, code = ("cancelled", "cancelled") if turn.stopping else ("failed", guess if guess != "root_failed" else "process_exit")
    except client.AcpError as exc:
        status, code = "failed", errors.classify(agent, str(exc), exc.code, session.conn.said() if session.conn else "")
        said = str(exc)
    except ValueError as exc:  # A model the session does not offer.
        status, code, detail = "failed", "root_failed", str(exc)
    except OSError:
        code = "process_exit"
    except Exception:
        code = "storage_failed" if state.storage_failed else "protocol_error"
    finally:
        now = time.time()
        turn.adapter.finish(now, status == "completed", usage if status == "completed" else None)
        gone = session.conn.close() if session.conn is not None else True
    result = state.finish(text, sid or pointer, status, code, identity=identity, cleanup=gone, cancel_event=request.inputs.cancel_event,
                          emit=request.emit)
    if result.is_error:
        shown = said_of(said or detail or (session.conn.said() if session.conn else ""))
        result = dataclasses.replace(result, failure_detail=detail or result.failure_detail, backend_said=shown)
    return result


HARNESS_REGISTRY.register("acp", AcpBackend)
