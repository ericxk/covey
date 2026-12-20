"""Asyncio HTTP/1.1 + WebSocket runtime server for per-``data_home`` ``covey-hub``.

Listens on ``127.0.0.1:<port>`` (plus optional public HTTPS), a ``0600`` control UDS
(``hub-<data_key>-ctrl.sock``) for status and non-blocking hot-handover ``drain``, and a ``0600``
dedicated tunnel UDS (``hub-<data_key>-tunnel.sock``) enforcing Ed25519 assertions. Exposes
``register_api_router()`` so business API endpoints can be mounted without altering the runtime core.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import json
import logging
import os
import ssl
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType

from covey.core import browser_client, local_paths
from covey.hub import (
    auth,
    auth_store,
    browser_proxy,
    config as hub_config,
    http_proto,
    passkey,
    protocol,
    state_bridge,
    version as hub_version,
    webpush,
    ws_hub,
    ws_proto,
)

_LOG = logging.getLogger(__name__)

DEFAULT_DRAIN_TIMEOUT = 2.5
CTRL_LINE_MAX = 64 * 1024


@dataclasses.dataclass(frozen=True)
class RequestContext:
    """Authenticated request context passed to routers registered via ``register_api_router()``."""

    device: Mapping[str, object]
    data_home: Path
    state_bridges: state_bridge.StateBridgeRegistry
    ws_hub: ws_hub.WsHub
    via_tunnel: bool


def _unlink_silent(path: Path | None) -> None:
    if path is not None:
        with contextlib.suppress(OSError):
            path.unlink()


async def _start_private_unix_server(callback, sock_path: Path, limit: int) -> asyncio.AbstractServer:
    """Bind a Unix domain socket with strict ``0600`` permissions inside a ``0700`` directory."""
    sock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(sock_path.parent, 0o700)
    _unlink_silent(sock_path)
    old_umask = os.umask(0o177)
    try:
        with browser_client.short(sock_path) as bind_name:
            server = await asyncio.start_unix_server(callback, path=bind_name, limit=limit)
    finally:
        os.umask(old_umask)
    with contextlib.suppress(OSError):
        os.chmod(sock_path, 0o600)
    return server


def _is_websocket_upgrade(request: http_proto.HttpRequest) -> bool:
    if request.method != "GET":
        return False
    upgrade = request.header("upgrade").lower()
    conn = request.header("connection").lower()
    return (
        upgrade == "websocket"
        and "upgrade" in conn
        and request.header("sec-websocket-version") == "13"
        and bool(request.header("sec-websocket-key"))
    )


class HubServer:
    """Single-``data_home`` asyncio ``covey-hub`` server with hot handover and extensible API routers."""

    def __init__(
        self,
        data_home: Path | str,
        cfg: hub_config.HubConfig,
        ctrl_sock_path: Path | str,
        tunnel_sock_path: Path | str,
        static_dir: Path | str | None = None,
        tunnel_verifier: auth.TunnelVerifier | None = None,
        extra_origins: Iterable[str] = (),
        throttle_seconds: float = auth_store.TIMESTAMP_THROTTLE_SECONDS,
    ):
        self.data_home = Path(data_home).expanduser().resolve()
        self.data_key = local_paths.data_key(self.data_home)
        self.cfg = cfg
        self.ctrl_sock_path = Path(ctrl_sock_path)
        self.tunnel_sock_path = Path(tunnel_sock_path)
        self.static_dir = Path(static_dir) if static_dir is not None else None

        self.store = auth_store.AuthStore(self.data_home, throttle_seconds=throttle_seconds)
        self.passkeys = passkey.PasskeyManager()
        self.vapid = webpush.VapidKeys(self.data_home)
        self.push_sender = webpush.WebPushSender(self.vapid, self.store)
        self.auth = auth.AuthService(
            store=self.store,
            cfg=cfg,
            passkeys=self.passkeys,
            vapid=self.vapid,
            tunnel_verifier=tunnel_verifier,
            extra_origins=extra_origins,
        )
        self.state_bridges = state_bridge.StateBridgeRegistry(self.data_home)
        self.ws_hub = ws_hub.WsHub()
        self.browser_proxy = browser_proxy.BrowserProxy(self.data_home)
        self.state_bridges.add_listener(self.ws_hub.on_state_event)
        self.auth.add_revocation_listener(self._on_device_revoked)

        self._api_routers: list = []
        self._http_server: asyncio.AbstractServer | None = None
        self._https_server: asyncio.AbstractServer | None = None
        self._ctrl_server: asyncio.AbstractServer | None = None
        self._tunnel_server: asyncio.AbstractServer | None = None
        self._drain_task: asyncio.Task | None = None

        self.bound_port: int = cfg.port
        self.bound_public_port: int = 0
        self.started_at: float = 0.0
        self.draining: bool = False
        self.stopped = asyncio.Event()
        self._inflight_http: int = 0
        self._inflight_zero = asyncio.Event()
        self._inflight_zero.set()

    def _on_device_revoked(self, device_id: str) -> None:
        self.ws_hub.kick_device(device_id)
        self.browser_proxy.kick_device(device_id)

    def register_api_router(self, router) -> None:
        """Mount a business API router ``(request, ctx) -> HttpResponse | None`` (sync or async)."""
        if router not in self._api_routers:
            self._api_routers.append(router)

    async def start(self) -> None:
        """Bind loopback HTTP, optional public HTTPS, 0600 ctrl UDS and 0600 tunnel UDS."""
        self.started_at = time.time()
        self.stopped.clear()
        self.draining = False

        self._http_server = await asyncio.start_server(
            lambda r, w: self._handle_client(r, w, via_tunnel=False, is_https=False),
            host=self.cfg.host,
            port=self.cfg.port,
            reuse_address=True,
            limit=http_proto.HEAD_MAX,
        )
        if self._http_server.sockets:
            self.bound_port = int(self._http_server.sockets[0].getsockname()[1])
            if self.bound_port != self.cfg.port:
                # Recompute exact loopback allowed origins when tests bind ephemeral port 0.
                updated = dataclasses.replace(self.cfg, port=self.bound_port)
                self.auth.allowed_origins = auth.build_allowed_origins(
                    updated, extra_origins=self.auth.allowed_origins
                )

        if self.cfg.public_enabled and self.cfg.own_tls_enabled:
            if Path(self.cfg.tls_cert).is_file() and Path(self.cfg.tls_key).is_file():
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                ctx.load_cert_chain(self.cfg.tls_cert, self.cfg.tls_key)
                self._https_server = await asyncio.start_server(
                    lambda r, w: self._handle_client(r, w, via_tunnel=False, is_https=True),
                    host=self.cfg.bind,
                    port=self.cfg.public_port,
                    ssl=ctx,
                    reuse_address=True,
                    limit=http_proto.HEAD_MAX,
                )
                if self._https_server.sockets:
                    self.bound_public_port = int(self._https_server.sockets[0].getsockname()[1])

        self._tunnel_server = await _start_private_unix_server(
            lambda r, w: self._handle_client(r, w, via_tunnel=True, is_https=True),
            self.tunnel_sock_path,
            limit=http_proto.HEAD_MAX,
        )
        self._ctrl_server = await _start_private_unix_server(
            self._handle_ctrl,
            self.ctrl_sock_path,
            limit=CTRL_LINE_MAX,
        )

    def _close_public_listeners(self) -> None:
        """Immediately stop accepting new HTTP/HTTPS/tunnel connections without blocking on ``wait_closed``."""
        for srv in (self._http_server, self._https_server, self._tunnel_server):
            if srv is not None:
                srv.close()
        self._http_server = None
        self._https_server = None
        self._tunnel_server = None

    def trigger_drain(
        self,
        grace_seconds: int = protocol.WS_RESTART_GRACE_SECONDS,
        drain_timeout: float = DEFAULT_DRAIN_TIMEOUT,
        reason: str = "upgrade",
    ) -> asyncio.Task:
        """Start non-blocking hot-handover drain immediately releasing listening sockets."""
        if self._drain_task is None:
            self.draining = True
            self.ws_hub.broadcast_restarting(grace_seconds=grace_seconds, reason=reason)
            # Release TCP listening port immediately (never call await server.wait_closed()).
            self._close_public_listeners()
            self._drain_task = asyncio.create_task(self._finish_drain(drain_timeout=drain_timeout, reason=reason))
        return self._drain_task

    async def _finish_drain(self, drain_timeout: float = DEFAULT_DRAIN_TIMEOUT, reason: str = "upgrade") -> None:
        try:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._inflight_zero.wait(), timeout=max(0.1, float(drain_timeout)))
            await self.ws_hub.close_all(protocol.WS_CLOSE_GOING_AWAY, f"hub restarting: {reason}")
            await self.browser_proxy.close_all(protocol.WS_CLOSE_GOING_AWAY, f"hub restarting: {reason}")
            self.store.flush_if_dirty(force=True)
            await self.state_bridges.stop_all()
            self.push_sender.close()
            if self._ctrl_server is not None:
                self._ctrl_server.close()
                self._ctrl_server = None
            _unlink_silent(self.tunnel_sock_path)
            _unlink_silent(self.ctrl_sock_path)
        finally:
            self.stopped.set()

    async def stop(self, drain_timeout: float = DEFAULT_DRAIN_TIMEOUT, reason: str = "shutdown") -> None:
        """Trigger graceful drain and await full shutdown."""
        task = self.trigger_drain(drain_timeout=drain_timeout, reason=reason)
        await task

    def status_snapshot(self) -> dict:
        """Return diagnostic status reported over the 0600 control UDS."""
        return {
            "ok": True,
            "pid": os.getpid(),
            "version": hub_version.HUB_VERSION,
            "api_version": hub_version.API_VERSION,
            "code_hash": hub_version.code_hash(),
            "data_home": str(self.data_home),
            "data_key": self.data_key,
            "port": self.bound_port,
            "public_port": self.bound_public_port,
            "draining": self.draining,
            "inflight_http": self._inflight_http,
            "ws_clients": len(self.ws_hub.sessions),
            "bots": list(self.state_bridges.bot_ids()),
            "uptime": round(max(0.0, time.time() - self.started_at), 2) if self.started_at else 0.0,
        }

    # Control UDS (hub-<data_key>-ctrl.sock, 0600) ----------------------------------------

    async def _handle_ctrl(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                ans = {"ok": False, "error": "invalid json"}
            else:
                ans = self._dispatch_ctrl(req if isinstance(req, dict) else {})
            writer.write((json.dumps(ans, ensure_ascii=False) + "\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=3.0)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    def _dispatch_ctrl(self, req: dict) -> dict:
        cmd = str(req.get("cmd") or "")
        if cmd == "ping":
            return self.status_snapshot()
        if cmd == "status":
            return {**self.status_snapshot(), "capabilities": self.auth.capabilities()}
        if cmd == "drain":
            grace = int(req.get("grace_seconds") or protocol.WS_RESTART_GRACE_SECONDS)
            drain_to = float(req.get("drain_timeout") or DEFAULT_DRAIN_TIMEOUT)
            reason = str(req.get("reason") or "upgrade")
            self.trigger_drain(grace_seconds=grace, drain_timeout=drain_to, reason=reason)
            return {"ok": True, "draining": True, "port": self.bound_port, "grace_seconds": grace}
        if cmd == "approve_login":
            approved = self.auth.approve_login(str(req.get("code") or ""))
            return {"ok": approved}
        if cmd == "issue_pair":
            ttl = float(req.get("ttl") or auth_store.DEFAULT_PAIR_TTL)
            token, path = self.store.issue_pair_token(ttl=ttl)
            return {"ok": True, "token": token, "path": str(path)}
        return {"ok": False, "error": f"unknown control command: {cmd}"}

    # HTTP/1.1 & WebSocket connection loop ------------------------------------------------

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        via_tunnel: bool,
        is_https: bool,
    ) -> None:
        peer_info = writer.get_extra_info("peername")
        peer = f"{peer_info[0]}:{peer_info[1]}" if isinstance(peer_info, tuple) and len(peer_info) >= 2 else "uds"
        sec_headers = http_proto.security_headers(is_https=is_https)
        try:
            while True:
                try:
                    request = await http_proto.read_request(
                        reader,
                        peer=peer,
                        via_tunnel=via_tunnel,
                        is_https=is_https,
                    )
                except http_proto.HttpError as exc:
                    resp = http_proto.api_error_response(exc.status, exc.code, exc.message)
                    writer.write(http_proto.format_response(resp, keep_alive=False, extra_headers=sec_headers))
                    await asyncio.wait_for(writer.drain(), 5.0)
                    return

                if request is None:
                    return

                if request.path in (protocol.WS_PATH, protocol.BROWSER_WS_PATH) and _is_websocket_upgrade(request):
                    upgraded = await self._handle_ws_upgrade(request, reader, writer, sec_headers)
                    if upgraded:
                        return
                    return

                self._inflight_http += 1
                self._inflight_zero.clear()
                try:
                    response = await self._dispatch_http(request)
                finally:
                    self._inflight_http = max(0, self._inflight_http - 1)
                    if self._inflight_http == 0:
                        self._inflight_zero.set()

                keep_alive = request.keep_alive and not self.draining
                wire_bytes = http_proto.format_response(
                    response,
                    keep_alive=keep_alive,
                    head_only=(request.method == "HEAD"),
                    extra_headers=sec_headers,
                )
                writer.write(wire_bytes)
                await asyncio.wait_for(writer.drain(), 15.0)
                if not keep_alive:
                    return
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return
        finally:
            with contextlib.suppress(OSError):
                writer.close()

    async def _handle_ws_upgrade(
        self,
        request: http_proto.HttpRequest,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        sec_headers: tuple[tuple[str, str], ...],
    ) -> bool:
        async def refuse(resp: http_proto.HttpResponse) -> bool:
            writer.write(http_proto.format_response(resp, keep_alive=False, extra_headers=sec_headers))
            await asyncio.wait_for(writer.drain(), 5.0)
            return False

        tunnel_err = self.auth.check_tunnel(request)
        if tunnel_err is not None:
            return await refuse(tunnel_err)

        origin_err = self.auth.check_origin(request)
        if origin_err is not None:
            return await refuse(origin_err)

        device = self.auth.current_device(request)
        if device is None:
            return await refuse(
                http_proto.api_error_response(401, "unauthorized", "valid covey_hub_session cookie required")
            )

        accept = ws_proto.accept_key(request.header("sec-websocket-key"))
        if request.path == protocol.WS_PATH:
            upgrade_resp = http_proto.HttpResponse(
                status=101,
                headers=(
                    ("Upgrade", "websocket"),
                    ("Connection", "Upgrade"),
                    ("Sec-WebSocket-Accept", accept),
                ),
            )
            writer.write(http_proto.format_response(upgrade_resp))
            await asyncio.wait_for(writer.drain(), 5.0)
            await self.ws_hub.serve_connection(device["device_id"], reader, writer)
            return True

        # /api/v1/browser/ws reverse proxy
        topic = request.query_param("topic")
        quality = request.query_param("quality")
        try:
            live_port, up_reader, up_writer = await self.browser_proxy.prepare(topic=topic, quality=quality)
        except browser_proxy.BrowserProxyError as exc:
            return await refuse(http_proto.api_error_response(exc.status, exc.code, exc.message))

        upgrade_resp = http_proto.HttpResponse(
            status=101,
            headers=(
                ("Upgrade", "websocket"),
                ("Connection", "Upgrade"),
                ("Sec-WebSocket-Accept", accept),
            ),
        )
        writer.write(http_proto.format_response(upgrade_resp))
        await asyncio.wait_for(writer.drain(), 5.0)
        await self.browser_proxy.relay(
            device_id=device["device_id"],
            live_port=live_port,
            client_reader=reader,
            client_writer=writer,
            up_reader=up_reader,
            up_writer=up_writer,
        )
        return True

    async def _dispatch_http(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse:
        # Mandatory Ed25519 + jti + owner_uid verification for EVERY request entering tunnel.sock.
        tunnel_err = self.auth.check_tunnel(request)
        if tunnel_err is not None:
            return tunnel_err

        if request.path == "/healthz" and request.method in ("GET", "HEAD"):
            return http_proto.json_response(
                200,
                {
                    "ok": True,
                    "version": hub_version.HUB_VERSION,
                    "api_version": hub_version.API_VERSION,
                    "code_hash": hub_version.code_hash(),
                    "draining": self.draining,
                },
            )

        try:
            auth_resp = self.auth.handle_http(request)
        except http_proto.HttpError as exc:
            return http_proto.api_error_response(exc.status, exc.code, exc.message)
        if auth_resp is not None:
            return auth_resp

        if request.path.startswith(f"{protocol.API_PREFIX}/") or request.path == protocol.API_PREFIX:
            csrf_err = self.auth.check_csrf_and_origin(request)
            if csrf_err is not None:
                return csrf_err
            device = self.auth.current_device(request)
            if device is None:
                return http_proto.api_error_response(401, "unauthorized", "valid covey_hub_session cookie required")
            ctx = RequestContext(
                device=MappingProxyType(device),
                data_home=self.data_home,
                state_bridges=self.state_bridges,
                ws_hub=self.ws_hub,
                via_tunnel=request.via_tunnel,
            )
            for router in self._api_routers:
                try:
                    handler = router.handle if hasattr(router, "handle") else router
                    result = handler(request, ctx)
                    if inspect.isawaitable(result):
                        result = await result
                except http_proto.HttpError as exc:
                    return http_proto.api_error_response(exc.status, exc.code, exc.message)
                except Exception as exc:  # noqa: BLE001 - convert unhandled router faults to 500 JSON
                    _LOG.exception("API router error on %s %s", request.method, request.path)
                    return http_proto.api_error_response(500, "internal_error", f"{type(exc).__name__}: {exc}")
                if result is not None:
                    return result
            return http_proto.api_error_response(404, "not_found", f"unknown endpoint {request.path}")

        if request.method in ("GET", "HEAD"):
            static_resp = http_proto.serve_static(
                self.static_dir,
                request.path,
                accept_encoding=request.header("accept-encoding"),
                if_none_match=request.header("if-none-match"),
            )
            if static_resp is not None:
                return static_resp

        return http_proto.api_error_response(404, "not_found", f"not found: {request.path}")
