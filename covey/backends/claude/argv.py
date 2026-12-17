"""How a turn's Claude CLI is started: its argv (stream_argv), its environment (turn_env) and where the
session's subagent transcripts are (subagents_dir). Which models its subagents run on is backends/claude/subagents.py."""

from __future__ import annotations

import json
import os
from pathlib import Path

from covey.backends.claude import subagents, tool_guard, upstream
from covey.backends.claude.sessions import ClaudeSessionStore, claude_projects_root
from covey.core.harness import CONSULT, EXTERNAL, LEAD, PROXY, READ, TOOL_NOTES
from covey.core import claude_retention, device_tools, plugin_inject, skill_scope
from covey.core.browser_client import MCP_SERVER as BROWSER_SERVER
from covey.core import home as homes
from covey.core.state import read_object
from covey.core.tool_limits_map import DEVICE_TOOLS, bridge_tools, limit as tool_limit

# No MCP server at all: the catalog's probe, and a turn held to READ, PROXY or CONSULT (none of the owner's MCP servers).
NO_MCP = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
# A READ, CONSULT or LEAD turn's tools (core/tool_limits_map.py READING): a project lead's (app/project/project_lead.py) keeps
# its Bridge tools. Those without a shell (READ_TOOLS alone, core/tool_limits_map.py DEVICE_TOOLS), so without covey device,
# have the device channel's reading tools from their ``bridge_workspace`` server (core/device_tools.py). A CONSULT one gets
# no MCP server at all.
READ_TOOLS = ("Read", "Grep", "Glob")
NO_AUTO_MEMORY = "CLAUDE_CODE_DISABLE_AUTO_MEMORY"  # Claude Code's auto memory off for the one process (turn_env).
# Claude Code's own scheduled tasks (CronCreate) off for every turn (turn_env): a durable one goes into the working
# directory's .claude/scheduled_tasks.json under that directory's one scheduler lock, which the next Claude Code started in
# the directory takes over once its holder is gone (2.1.331: "recovering stale scheduler lock"); a turn's process is gone
# when the turn ends, and the topics, the butler and the leads share their directories: another turn would run a task one
# made, with its own tools and limits (as agy took over the conversations of the turns beside it, T1167). Covey has its own
# (到点回来看, 周期任务).
NO_CRON = "CLAUDE_CODE_DISABLE_CRON"
# The instruction files of a topic that keeps off this machine's files (``options[EXTERNAL]``) that its turn's
# ``claudeMdExcludes`` leaves out (``md_excludes``): these in the home, the top-level ones in each directory above it. Never a
# ``.claude/`` above the home: under the user's HOME that is ~/.claude/CLAUDE.md, the user's own (its
# CLAUDE_CODE_DISABLE_CLAUDE_MDS would drop that too: T923 VERIFY-P1 V2).
HOME_MDS = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules/**")
ABOVE_MDS = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md")
# Claude Code hooks an extension's ``claude_turn`` (core/extensions.py) gives the turn: event name -> matcher groups, as
# Claude Code's settings write them. Each package puts its own here; backends/claude/bridge.py merges every package's by
# event (merge_hooks) and they go into the turn's one --settings, never on a 代答 turn (its hooks are its tool guard's alone)
# or a CONSULT one (it keeps nothing it was given). A hook's command runs where that Claude Code runs: on the device, for a
# device's turn. After Wyu981011/covey 50fc367e (its second half).
TURN_HOOKS = "claude_turn_hooks"


def merge_hooks(*given) -> dict:
    """The hooks tables of ``given`` (each {event: [matcher group, ...]} or empty) merged by event: an event's groups in the
    order given, none replacing another's. ValueError for a table of another shape."""
    merged = {}
    for hooks in given:
        if not hooks:
            continue
        if not isinstance(hooks, dict) or not all(isinstance(event, str) and isinstance(groups, (list, tuple))
                                                  for event, groups in hooks.items()):
            raise ValueError(f"{TURN_HOOKS} must map a Claude Code hook event to a list of matcher groups, got {hooks!r}")
        for event, groups in hooks.items():
            merged.setdefault(event, []).extend(groups)
    return merged


def started_home(ctx) -> str:
    """The home a turn started from: its topic's (core/home.py ``of``: the one a topic that started in the home started in,
    so a service moved to another home keeps it; the service's --workdir for any other) when the turn's directory is it;
    '' for a turn in another directory, or on a device."""
    if getattr(ctx, "device", "") or not getattr(ctx, "default_workdir", None) or not getattr(ctx, "workdir", None):
        return ""
    home = homes.of(ctx)
    try:
        return str(home) if Path(ctx.workdir).resolve() == Path(home).resolve() else ""
    except (OSError, RuntimeError):
        return ""


def home_hooks(ctx) -> dict:
    """The home-search hook (backends/claude/tool_guard.py) of a turn started from the home (``started_home``): no Bash,
    Grep or Glob call of it walks the whole home unbounded. Empty for a turn elsewhere, or on a device (the hook would run
    there, where this machine's script is not)."""
    home = started_home(ctx)
    return tool_guard.home_search_settings(home) if home else {}


def guard_hooks(ctx) -> dict:
    """The hook of a turn held to nothing on this machine (core/danger_guard.py, 本机高危命令拦截): Bash, Read and Grep;
    from the home (``started_home``) the home-search rule rides on it. Empty on a device: the hook would run there."""
    return {} if getattr(ctx, "device", "") else tool_guard.guard_settings(started_home(ctx))


def md_excludes(ctx) -> list:
    """The ``claudeMdExcludes`` of a turn: the instruction files its 专项 and repositories leave out (``options``'
    DOC_EXCLUDES, core/skill_scope.py, as given: paths and globs), and for a topic that keeps off this machine's files
    (``options[EXTERNAL]``) the home's own instruction files (``HOME_MDS``) and the top-level ones of every directory above
    it (``ABOVE_MDS``), by its path as given and its real path; [] for a turn with neither. A home that is the user's own
    HOME keeps its ``.claude/`` (the user's CLAUDE.md, ``user_claude``). A repository's own files are elsewhere and load as
    before. When there are any, the user's own list (their settings.json's, as ``skill_overrides`` reads it) comes first,
    so it holds whether Claude Code merges the flag's list with it or puts it in its place; on a device only these."""
    out = list(skill_scope.excludes_of(ctx))
    found = ctx.options.get(EXTERNAL) or {}
    if isinstance(found, dict) and found.get("home"):
        users = user_claude()
        for form in dict.fromkeys((os.path.normpath(str(found["home"])), os.path.realpath(str(found["home"])))):
            home = Path(form)
            out += [str(home / name) for name in HOME_MDS
                    if not (name.startswith(".claude/") and os.path.realpath(home / ".claude") in users)]
            out += [str(folder / name) for folder in home.parents for name in ABOVE_MDS]
    if out and not getattr(ctx, "device", ""):
        own = read_object(claude_retention.settings_path()).get("claudeMdExcludes")
        out = [item for item in (own if isinstance(own, list) else ()) if isinstance(item, str)] + out
    return list(dict.fromkeys(out))


# What a skill a turn's 专项 and repositories deny is to Claude Code (``skill_overrides``): hidden from the model, still
# there for the user's own /<name>. One the user turned ``off`` stays off.
HIDDEN = "user-invocable-only"
OFF = "off"


def skill_overrides(ctx) -> dict:
    """The ``skillOverrides`` of a turn whose policy denies skills (core/skill_scope.py): the user's own (the settings.json
    Claude Code reads, ``CLAUDE_CONFIG_DIR``'s when it is set, else ``~/.claude``'s: core/claude_retention.py
    ``settings_path``; so they hold whether Claude Code merges the flag's map over them or puts it in their place) with
    each denied skill ``HIDDEN`` unless the user has it ``OFF``, by name; {} for a turn that denies none. On a device the
    device's own settings are its, and only the denied ones are given."""
    denied = skill_scope.policy_of(ctx).deny
    if not denied:
        return {}
    found = {} if getattr(ctx, "device", "") else read_object(claude_retention.settings_path()).get("skillOverrides")
    own = {str(name): value for name, value in (found if isinstance(found, dict) else {}).items() if isinstance(value, str)}
    own.update({name: OFF if own.get(name) == OFF else HIDDEN for name in denied})
    return dict(sorted(own.items()))


def user_claude() -> set:
    """The real paths of the user's own Claude Code directory (``CLAUDE_CONFIG_DIR``, ``~/.claude``)."""
    found = {os.path.realpath(os.path.join(os.path.expanduser("~"), ".claude"))}
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        found.add(os.path.realpath(os.environ["CLAUDE_CONFIG_DIR"]))
    return found


def stream_argv(backend, ctx, session_id=None, *, catalog=False, instructions=""):
    argv = [
        *ctx.backend_cmd,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--replay-user-messages",
        "--permission-prompt-tool",
        "stdio",
    ]
    if catalog:
        # Catalog discovery submits no prompt and loads no project MCP servers,
        # tools or hooks. The regular runtime keeps the user's CLI configuration.
        argv += [
            *NO_MCP,
            "--settings",
            '{"disableAllHooks":true}',
            "--tools",
            "",
        ]
    else:
        if session_id:
            argv += ["--resume", session_id]
            if ctx.options.get("resume_at"):
                # ↩️ 回退: the session's chain up to this entry only; the turn hangs its messages under it.
                argv += ["--resume-session-at", ctx.options["resume_at"]]
        elif ctx.options.get("fork_session"):
            argv += ["--resume", ctx.options["fork_session"]]
            if ctx.options.get("fork_at"):
                # A track of the butler (core/butler_tracks.py): the fork's chain ends at this entry, so a turn of
                # the source that is still running (its question already written) is not carried over.
                argv += ["--resume-session-at", ctx.options["fork_at"]]
            argv += ["--fork-session"]
        if instructions:
            # On every invocation; a resumed session keeps its first one's (app/turns/sessions.py marks those).
            argv += ["--append-system-prompt", instructions]
        resolver = getattr(backend, "resolve_argv_settings", None)
        model, effort = resolver(ctx) if callable(resolver) else (ctx.model, ctx.effort)
        if effort in ("none", "minimal") and ctx.options.get("claude_provider_handled"):
            effort = ""
        if model:
            argv += ["--model", model]
        if effort:
            argv += ["--effort", effort]
        if ctx.skip_permissions:
            argv += ["--dangerously-skip-permissions"]
        limit = tool_limit(ctx)
        # A lead's or read turn that may use the devices: their reading tools (core/device_tools.py), after its Bridge tools.
        devices = device_tools.server(ctx, DEVICE_TOOLS)
        effective_mcp = plugin_inject.effective_mcp_config(ctx)
        if effective_mcp and bridge_tools(ctx):
            # Core Bridge tools and allowed plugin MCP servers beside the user's own MCP servers, each allowed without
            # asking; plugin MCPs are already stripped on CONSULT/PROXY/READ and ordered after bridge/bridge_workspace.
            servers = dict(effective_mcp.get("mcpServers") or {})
            if devices:
                servers["bridge_workspace"] = devices
            meta = ctx.options.get(plugin_inject.MCP_META_OPTION)
            plugin_meta = meta if isinstance(meta, dict) else {}
            config = {**effective_mcp, "mcpServers": always_load(plugin_inject.ordered_mcp_servers(servers, plugin_meta),
                                                                 plugin_meta)}
            argv += ["--mcp-config", json.dumps(config, ensure_ascii=False, separators=(",", ":")),
                     "--allowedTools", ",".join("mcp__" + name for name in config.get("mcpServers", {}))]
        if limit == CONSULT:
            # A 协作 ask (core/harness.py CONSULT): Read, Grep and Glob and no MCP server at all, whatever the options
            # carry (the Bridge's tools, a lead's tool list): what the turn was given before it was held to this is dropped
            # here, the last word before the CLI starts. No shell, so no write and no network; no AskUserQuestion either.
            argv += ["--tools", ",".join(READ_TOOLS), *NO_MCP]
        elif limit in (READ, PROXY):
            # Its tools narrowed (core/harness.py TOOL_LIMIT), with none of the owner's MCP servers; plugin MCPs are
            # stripped in effective_mcp so PROXY/READ never bypass --strict-mcp-config.
            argv += ["--tools", ",".join(READ_TOOLS if limit == READ else tool_guard.TOOLS)]
            if devices and not effective_mcp:
                argv += ["--strict-mcp-config", "--mcp-config",
                         json.dumps({"mcpServers": always_load({"bridge_workspace": devices}, {})}, ensure_ascii=False,
                                    separators=(",", ":")),
                         "--allowedTools", "mcp__bridge_workspace"]
            else:
                argv += [] if effective_mcp else NO_MCP
        elif limit == LEAD:
            # A project's lead (core/harness.py LEAD, app/project/project_lead.py): Claude Code's own tools narrowed to reading; the
            # MCP tools above (its Bridge tools) are not among the built-in ones --tools names, so they stay.
            argv += ["--tools", ",".join(READ_TOOLS)]
        # Its subagents' read-only Explore on Haiku (backends/claude/subagents.py), unless the setting says "same" or
        # the app sets the subagents' model (a retry after a refusal).
        argv += subagents.argv(ctx)
        # One --settings: a turn an extension's hook gave a relay (backends/claude/upstream.py), its compaction included,
        # talks to the model through it;
        # a 代答 turn's shell and edit tools go through its PreToolUse hook (backends/claude/tool_guard.py); a turn held to
        # nothing has the danger guard's (guard_hooks, the home-search rule with it), a READ or LEAD one started from the
        # home the home-search hook (home_hooks), ahead of the extensions' (TURN_HOOKS); a CONSULT one none; a topic that
        # keeps off this machine's files, or whose 专项 or repositories leave instruction files out, leaves them out
        # (``md_excludes``), and the skills they deny are hidden from the model (``skill_overrides``).
        settings = upstream.settings(ctx)
        excluded = md_excludes(ctx)
        if excluded:
            settings["claudeMdExcludes"] = excluded
        overrides = skill_overrides(ctx)
        if overrides:
            settings["skillOverrides"] = overrides
        if limit == PROXY:
            settings["hooks"] = tool_guard.settings(ctx.options.get(TOOL_NOTES, ""))
        elif limit != CONSULT:
            hooks = merge_hooks(home_hooks(ctx) if limit else guard_hooks(ctx), ctx.options.get(TURN_HOOKS))
            if hooks:
                settings["hooks"] = hooks
        argv += ["--settings", json.dumps(settings, ensure_ascii=False)] if settings else []
    return backend.wrap_argv(argv, ctx)


def always_load(servers, plugin_meta):
    """``servers`` (``--mcp-config``'s) with ``alwaysLoad`` on each whose tools load with the session instead of being
    found through tool search: the Bridge's own (the butler's, a lead's: a Bridge tool called beside tool search went out
    with no arguments and was refused, the first call of topic_start and of topic_send) and a plugin's that asks for it
    (``eager_hint`` "eager"). The browser's and a lazy plugin's stay behind tool search. Claude Code reads it per server
    (2.1.310 and later): one eager server used to turn tool search off for the whole process (ENABLE_TOOL_SEARCH=false),
    and every lazy neighbour's tools loaded with it."""
    def eager(name):
        if name in plugin_meta:
            return isinstance(plugin_meta[name], dict) and plugin_meta[name].get("eager_hint") == "eager"
        return name != BROWSER_SERVER
    return {name: ({**config, "alwaysLoad": True} if isinstance(config, dict) and eager(name) else config)
            for name, config in servers.items()}


def subagents_dir(ctx, session_id, env):
    """The directory of the session's subagent transcripts; None before the session is known or while
    no subagent has written one."""
    if not session_id:
        return None
    # Under either of the workdir's directories, the session's transcript there or not.
    for directory in ClaudeSessionStore(claude_projects_root(env)).project_dirs(ctx.workdir):
        candidate = directory / session_id / "subagents"
        if candidate.is_dir():
            return candidate
    return None


def turn_env(ctx, env):
    """The environment of a turn's Claude Code: ``env`` with the session state events on. Tool search stays Claude
    Code's own: the servers whose tools load with the session say so themselves (``always_load``). Its subagents' model as
    backends/claude/subagents.py says. A 代答 turn neither reads nor writes Claude Code's own memory (``NO_AUTO_MEMORY``):
    the repository's MEMORY.md is every topic's of that workspace, and what such a turn said must reach none of them, nor
    what they noted reach it (docs/proxy.md). Nor does a turn an extension's hook put behind a relay
    (backends/claude/upstream.py ``settings``), as before 敏感词脱敏 was taken out, when its relay and the term relay
    shared the one setting. Claude Code's own scheduled tasks are off for every turn (``NO_CRON``)."""
    child = {**subagents.turn_env(ctx, env), "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
             "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1", NO_CRON: "1"}
    if tool_limit(ctx) == PROXY or upstream.settings(ctx):
        child[NO_AUTO_MEMORY] = "1"
    return child
