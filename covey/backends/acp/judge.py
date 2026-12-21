"""One tool-free ephemeral question to a verified ACP agent (AcpBackend.ask_once, HarnessCapabilities.ask_once).

Starts a fresh process for each background question without ``approve_args``, refuses every ``session/request_permission``
and interactive elicitation request, opens an ephemeral session (``mcpServers: []`` and
``_meta: {"covey": {"ephemeral": True}}``), falls back unsupported reasoning levels (such as ``low``) to the lightest
available level or empty, and always tears down via ``session/cancel`` (when running) -> ``session/close`` -> process
group reaping before returning or raising ``AskFailed``.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from covey.backends.acp import client, errors
from covey.core import acp_agents, budgets, one_shot, paths as core_paths
from covey.core.failure import said_of
from covey.core.harness import AskFailed
from covey.core.result import MAX_REPLY_BYTES
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)
GRACE_MAX_SECONDS = 1.5
GRACE_MIN_SECONDS = 0.25
CANCEL_WAIT_SECONDS = 0.6
CLOSE_WAIT_SECONDS = 0.8


class _AskTimeout(Exception):
    """Internal signal raised when the soft deadline expires and cleanup should begin."""


def lightest_effort(levels, requested: str) -> str:
    """Resolve ``requested`` against ``levels``: keep if supported; for unsupported ``low`` pick the lightest available
    level; for other unsupported levels clamp downward via ``core/budgets.py``; return '' when no levels exist."""
    wanted = str(requested or "").strip()
    if not wanted:
        return ""
    ordered = list(budgets.ladder(levels or ()))
    if not ordered:
        return ""
    if wanted in ordered:
        return wanted
    if wanted == "low":
        return ordered[0]
    return budgets.Budgets(tuple(ordered), ordered[0]).runs(wanted)


def _catalog_levels(row) -> list[str]:
    if not isinstance(row, dict):
        return []
    return [
        item["effort"].strip()
        for item in row.get("supported_reasoning_levels") or ()
        if isinstance(item, dict) and isinstance(item.get("effort"), str) and item["effort"].strip()
    ]


def choose(backend, ctx, follow: str = "", effort: str = ""):
    """Select ``(agent, full_model, bare_model, chosen_effort, catalog_known)`` for an ACP one-shot call."""
    catalog = backend.model_catalog(ctx) or {}
    wanted = str(follow or "").strip()
    if wanted:
        agent, bare = acp_agents.for_model(wanted)
        if agent is None or not agent.verifies("ask_once"):
            return agent, wanted, bare, "", wanted in catalog
        if wanted in catalog:
            return agent, wanted, bare, lightest_effort(_catalog_levels(catalog[wanted]), effort), True
        return agent, wanted, bare, str(effort or "").strip(), False

    for full_model, row in catalog.items():
        agent, bare = acp_agents.for_model(full_model)
        if agent is not None and agent.verifies("ask_once"):
            return agent, full_model, bare, lightest_effort(_catalog_levels(row), effort), True

    for agent in acp_agents.agents().values():
        if agent.verifies("ask_once"):
            return agent, "", "", str(effort or "").strip(), False
    return None, "", "", "", False


def model_of(backend, ctx, follow: str = "") -> str:
    """The prefixed model id ``ask_once`` would run on without starting a process ('' when none is verified)."""
    agent, full_model, _bare, _effort, _known = choose(backend, ctx, follow=follow)
    if agent is None or not agent.verifies("ask_once"):
        return ""
    return full_model


def _reject_permission(options) -> dict:
    """Refuse every permission request unconditionally: prefer reject_once/reject_always, else cancelled."""
    for want in ("reject_once", "reject_always"):
        chosen = next(
            (
                opt["optionId"]
                for opt in options or ()
                if isinstance(opt, dict) and opt.get("kind") == want and isinstance(opt.get("optionId"), str)
            ),
            "",
        )
        if chosen:
            return {"outcome": {"outcome": "selected", "optionId": chosen}}
    return {"outcome": {"outcome": "cancelled"}}


def _failure_reason(agent, message: str, code=None, stderr: str = "") -> str:
    classified = errors.classify(agent, message, code, stderr)
    if classified != "root_failed":
        return classified
    combined = "\n".join(part for part in (message, stderr) if part)
    return one_shot.reason_of(combined, default="model_error")


def _close_session(session, on_message, hard_deadline: float) -> None:
    """Best-effort ``session/close`` with a tight deadline; never raises or masks the primary outcome."""
    conn = session.conn
    if conn is None or not session.session_id:
        return
    remaining = hard_deadline - time.monotonic()
    close_limit = min(CLOSE_WAIT_SECONDS, max(0.15, remaining - 0.1))
    close_until = time.monotonic() + close_limit

    def close_tick():
        if time.monotonic() >= close_until:
            raise _AskTimeout()

    try:
        rid = conn.request("session/close", {"sessionId": session.session_id})
        conn.wait(rid, on_message, close_tick)
    except (_AskTimeout, client.AcpError, OSError) as exc:
        LOG.debug("acp ask_once session/close ignored for %s: %s", session.agent.name, type(exc).__name__)


def ask_once(backend, ctx, system: str, data: str, *, limit: float, cwd=None, follow: str = "", effort: str = "") -> str:
    """Run one tool-free ephemeral question through a verified ACP agent; return reply text or raise ``AskFailed``."""
    agent, full_model, bare_model, chosen_effort, catalog_known = choose(backend, ctx, follow=follow, effort=effort)
    if agent is None:
        raise AskFailed("model_unavailable" if follow else "not_one_shot", said_of(f"ACP 没有可用的模型：{follow}" if follow else "没有通过无工具单轮问答校验的 ACP agent"))
    if not agent.verifies("ask_once"):
        raise AskFailed("not_one_shot", said_of(f"{agent.title} 未通过无工具单轮问答校验"))

    folder = Path(cwd) if cwd is not None else core_paths.tmpdir(Path(ctx.state_dir)) / "acp-judge"
    ensure_private_dir(folder)

    total = max(0.5, float(limit))
    grace = min(GRACE_MAX_SECONDS, max(GRACE_MIN_SECONDS, total * 0.25))
    started = time.monotonic()
    hard_deadline = started + total
    soft_deadline = started + max(0.2, total - grace)

    chunks: list[str] = []
    notices: list[str] = []
    state = {"prompting": False, "timed_out": False, "cancel_sent": False, "cancel_until": 0.0}
    holder: dict[str, client.Session] = {}

    def on_message(row):
        method = row.get("method")
        params = row.get("params") if isinstance(row.get("params"), dict) else {}
        session = holder["session"]
        conn = session.conn
        if method == "session/update":
            if params.get("sessionId") != session.session_id:
                return
            update = params.get("update")
            if not isinstance(update, dict):
                return
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content")
                if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
                    chunks.append(content["text"])
            elif kind == "notice":
                parts = [str(update.get(k) or "").strip() for k in ("title", "description") if update.get(k)]
                if parts:
                    notices.append(" — ".join(parts))
        elif method == "session/request_permission" and "id" in row:
            conn.reply(row["id"], _reject_permission(params.get("options")))
        elif method == "elicitation/create" and "id" in row:
            conn.reply(row["id"], {"action": "decline"})
        elif "id" in row:
            conn.reply(row["id"], error=(-32601, f"Covey 没有实现 {method}"))

    def tick():
        now = time.monotonic()
        if not state["timed_out"]:
            if now < soft_deadline:
                return
            state["timed_out"] = True
            session = holder["session"]
            if state["prompting"] and session.session_id and session.conn is not None:
                try:
                    session.conn.notify("session/cancel", {"sessionId": session.session_id})
                    state["cancel_sent"] = True
                    state["cancel_until"] = min(hard_deadline - 0.35, now + CANCEL_WAIT_SECONDS)
                    return
                except (client.AcpError, OSError) as exc:
                    LOG.debug("acp ask_once session/cancel failed for %s: %s", agent.name, type(exc).__name__)
            raise _AskTimeout()
        if now >= state["cancel_until"]:
            raise _AskTimeout()

    argv = agent.argv(bare_model, auto=False)
    env = client.agent_env(agent, ctx)
    session = holder["session"] = client.Session(agent, ctx, argv, env, folder, on_message=on_message, tick=tick)

    try:
        try:
            session.start(questions=False)
        except OSError as exc:
            raise AskFailed("spawn_failed", said_of(exc)) from None

        session.rules = system
        opened = session.fresh({
            "cwd": str(folder),
            "mcpServers": [],
            "_meta": {"covey": {"ephemeral": True}},
        })

        opt_id, session_levels, _cur = client.thought_level_of(opened)
        if opt_id and session_levels:
            effective_effort = lightest_effort(session_levels, chosen_effort)
        elif not catalog_known and not opt_id:
            effective_effort = ""
        else:
            effective_effort = chosen_effort

        try:
            session.choose_model(opened, bare_model, effort=effective_effort)
        except ValueError as exc:
            if effective_effort and "思考强度" in str(exc):
                session.choose_model(opened, bare_model, effort="")
            else:
                raise AskFailed("model_unavailable", said_of(exc)) from None

        words = (
            f"{system}\n\n{data}"
            if system and not (session.offer.system_prompt and not session.rules_in_prompt)
            else data
        )
        state["prompting"] = True
        try:
            result = session.call(
                "session/prompt",
                {"sessionId": session.session_id, "prompt": [{"type": "text", "text": words}]},
            )
        finally:
            state["prompting"] = False

        if state["timed_out"]:
            raise AskFailed("timeout")

        stop = result.get("stopReason")
        text = "".join(chunks).strip()
        spent, _reset = errors.quota(agent, [*notices, *([text] if "\n" not in text else [])], time.time())
        if spent:
            raise AskFailed("quota_exhausted", said_of(spent))
        if stop == "refusal":
            raise AskFailed("policy_refusal", said_of(text))
        if stop != "end_turn":
            raise AskFailed("model_error", said_of(f"{agent.title} 未完成回答（stopReason={stop}）"))
        if errors.ERROR_REPLY.match(text):
            raise AskFailed(_failure_reason(agent, text), said_of(text))
        if not text:
            raise AskFailed("bad_output")
        if len(text.encode("utf-8")) > MAX_REPLY_BYTES:
            raise AskFailed("too_long")
        return text
    except _AskTimeout:
        raise AskFailed("timeout") from None
    except client.Closed:
        if state["timed_out"]:
            raise AskFailed("timeout") from None
        stderr = session.conn.said() if session.conn is not None else ""
        spent, _reset = errors.quota(agent, [stderr], time.time())
        if spent:
            raise AskFailed("quota_exhausted", said_of(spent))
        code = _failure_reason(agent, stderr, None, stderr) if stderr else "exit_nonzero"
        raise AskFailed(code, said_of(stderr)) from None
    except client.AcpError as exc:
        if state["timed_out"]:
            raise AskFailed("timeout") from None
        words_text = errors.words_of(exc)
        stderr = session.conn.said() if session.conn is not None else ""
        spent, _reset = errors.quota(agent, [*errors.parts(exc), stderr], time.time())
        if spent:
            raise AskFailed("quota_exhausted", said_of(spent))
        raise AskFailed(_failure_reason(agent, words_text, exc.code, stderr), said_of(exc)) from None
    finally:
        if session.conn is not None:
            if state["prompting"] and not state["cancel_sent"] and session.session_id:
                try:
                    session.conn.notify("session/cancel", {"sessionId": session.session_id})
                    state["cancel_sent"] = True
                except (client.AcpError, OSError) as exc:
                    LOG.debug("acp ask_once final session/cancel ignored for %s: %s", agent.name, type(exc).__name__)
            _close_session(session, on_message, hard_deadline)
            session.conn.close(grace=0.25 if state["timed_out"] else 1.0)
