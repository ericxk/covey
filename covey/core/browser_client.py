"""Where the 常驻浏览器 lives and the client of its socket (docs/browser.md): the Manager asks whether it runs, a topic's
browser tools (core/browser_mcp.py) send it their calls, a turn gets those tools (``mcp_server``).

The browser's home is ``<data home>/web-browser``: the login profile (``profile/``) and the profile's lock file
(PROFILE_LOCK, a whole-file ``flock`` held by whoever runs a Chromium on the profile), shared with an extension's one-shot
browser commands; the service's own files are in ``service/`` under it (socket, single-instance lock, log, ``state.json``,
screenshots). The protocol: one JSON request a line, answered by lines whose last carries ``"done": true``. Standard
library only.
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from covey.core import local_paths, paths
from covey.core.tool_limits_map import CONSULT, LEAD, PROXY, READ, limit as tool_limit

HOME = "web-browser"
PROFILE = "profile"
PROFILE_LOCK = "web-linux.lock"  # The name the extension's one-shot commands have used for it from the start.
SERVICE = "service"
DISK_CACHE = "disk-cache"
SOCKET = "browser.sock"
MCP_SERVER = "bridge_browser"  # The turn's MCP server of the browser tools: mcp__bridge_browser__<tool> in Claude Code.
NO_BROWSER_LIMITS = frozenset({CONSULT, PROXY, READ, LEAD})
PING_SECONDS = 1  # A turn's start waits at most this long on a service that took the ping but has not answered.
_DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_NUMERIC_LABEL = re.compile(r"^(?:0x[0-9a-f]+|[0-9]+)$")


@dataclass(frozen=True)
class LnaRules:
    """Trusted HTTPS hostnames and leading-dot suffixes allowed Chromium Local Network Access."""

    exact: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.exact or self.suffixes)


class Unreachable(OSError):
    """No service took the request: nothing was asked of it."""


def home(data_home: Path | None = None) -> Path:
    return Path(data_home or paths.data_home()) / HOME


def data_home_of(home_dir: Path) -> Path:
    """Data home corresponding to browser ``home_dir`` (``<data>/web-browser`` -> ``<data>``, else ``home_dir``)."""
    path = Path(home_dir)
    return path.parent if path.name == HOME else path


def runtime_root(home_dir: Path, probe_write: bool = False) -> Path:
    """Short host-local runtime root shared by the persistent browser service and browser skill CLI."""
    return local_paths.browser_runtime_root(data_home_of(home_dir), probe_write=probe_write)


def service_dir(home_dir: Path) -> Path:
    return Path(home_dir) / SERVICE


def profile_lock(home_dir: Path) -> Path:
    return Path(home_dir) / PROFILE_LOCK


def disk_cache_dir(home_dir: Path) -> Path:
    return runtime_root(home_dir) / DISK_CACHE


def log_file(home_dir: Path) -> Path:
    """Host-local log file for the persistent browser service (falls back to legacy ``service/service.log``)."""
    try:
        return local_paths.service_logs_dir(data_home_of(home_dir), probe_write=False) / "browser-service.log"
    except OSError:
        return service_dir(home_dir) / "service.log"


@contextlib.contextmanager
def short(path: Path):
    """``path`` as a socket address: AF_UNIX takes ~108 bytes, so a longer one goes through its folder's descriptor."""
    path = Path(path)
    if len(os.fsencode(str(path))) < 100:
        yield str(path)
        return
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        yield f"/proc/self/fd/{fd}/{path.name}"
    finally:
        os.close(fd)


def connect(home_dir: Path, request: dict) -> socket.socket:
    """A connection to the service with ``request`` sent on it; Unreachable when none took it."""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(5)
        with short(service_dir(home_dir) / SOCKET) as name:
            client.connect(name)
        client.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode())
    except OSError as exc:
        client.close()
        raise Unreachable(f"{type(exc).__name__}: {exc}") from None
    return client


def call(home_dir: Path, request: dict, *, timeout: float = 60, on_line=None) -> dict:
    """``request`` to the service on ``home_dir``: its last line (``done`` dropped), the lines before it to ``on_line``.
    Unreachable when it was not asked; another OSError (a timeout) once it was; {} when the connection ended without a
    last line (the service went away on the way)."""
    client = connect(home_dir, request)
    with client, client.makefile("r", encoding="utf-8") as reader:
        client.settimeout(timeout)
        for line in reader:
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if payload.pop("done", False):
                return payload
            if on_line is not None:
                on_line(payload)
    return {}


def origin_of(url) -> str:
    """The origin of a page at ``url`` as a browser sends it (``scheme://host[:port]``, lower case, no default port), '' when
    it is not an http(s) address."""
    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _valid_lna_host(host: str) -> bool:
    if not host or len(host) > 253 or "." not in host:
        return False
    labels = host.split(".")
    if len(labels) < 2 or not all(_DNS_LABEL.fullmatch(label) for label in labels):
        return False
    if labels[-1].isdigit() or all(_NUMERIC_LABEL.fullmatch(label) for label in labels):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


def parse_lna_rules(raw: str | None) -> LnaRules:
    """Parse comma- or whitespace-separated trusted HTTPS hosts and suffixes; unsafe or malformed entries are ignored.

    Accepts exact hostnames (``cloud.example.com``) and leading-dot suffixes (``.example.com``, normalizing
    ``*.example.com`` to ``.example.com``). Rejects empty tokens, bare wildcards, single-label/bare TLDs, IP
    literals, schemes, ports and paths.
    """
    exact: list[str] = []
    suffixes: list[str] = []
    seen_exact: set[str] = set()
    seen_suffixes: set[str] = set()
    for item in re.split(r"[\s,]+", str(raw or "")):
        token = item.strip().lower()
        if not token:
            continue
        if token.startswith("*."):
            token = "." + token[2:]
        if token.startswith("."):
            host = token[1:]
            if _valid_lna_host(host):
                suffix = "." + host
                if suffix not in seen_suffixes:
                    seen_suffixes.add(suffix)
                    suffixes.append(suffix)
        elif _valid_lna_host(token):
            if token not in seen_exact:
                seen_exact.add(token)
                exact.append(token)
    return LnaRules(tuple(exact), tuple(suffixes))


def match_lna_origin(url: str, rules: LnaRules) -> str:
    """Return exact ``https://host[:port]`` when ``url`` is HTTPS and matches ``rules``, else ''."""
    if not rules:
        return ""
    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if not _valid_lna_host(host):
        return ""
    if host not in rules.exact and not any(host.endswith(suffix) for suffix in rules.suffixes):
        return ""
    return f"https://{host}" + (f":{port}" if port and port != 443 else "")


def ping(home_dir: Path, timeout: float = 3) -> dict:
    return call(home_dir, {"cmd": "ping"}, timeout=timeout)


def takes_tools(ctx) -> bool:
    """Whether a turn may carry the browser tools: a topic's turn on this machine that may change things (not a 协作 ask,
    代答, a read-only or a lead's turn)."""
    return not getattr(ctx, "device", "") and bool(getattr(ctx, "topic_id", "")) and tool_limit(ctx) not in NO_BROWSER_LIMITS


def mcp_server(ctx) -> dict | None:
    """The browser tools of a turn (``{command, args, env}`` of bin/covey_browser_mcp.py for its topic), or None: only a turn
    that ``takes_tools``, and only while the service runs. A Manager started from a release without it (deploys do not
    replace the Manager, docs/deploy.md) never starts one: its turns get no tools that could only fail. A service that answers
    slowly runs."""
    if not takes_tools(ctx):
        return None
    try:
        ping(home(), timeout=PING_SECONDS)
    except Unreachable:
        return None
    except OSError:
        pass
    return {"command": sys.executable,
            "args": ["-B", str(paths.entry_script("covey_browser_mcp.py")), "--home", str(home()), "--topic", ctx.topic_id],
            "env": {}}
