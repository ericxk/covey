"""Deployment configuration for the local web hub: ports, public addresses, bind host and TLS paths.

Only machine-specific deployment parameters live here (ports, public listener addresses, bind interface and
owner-supplied certificate paths); there are no feature toggles. All variables are read through
``covey.core.env.get`` so service manifests and direct environments agree.

Standard library and ``covey.core`` only.
"""
from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from covey.core import env as cenv

_LOG = logging.getLogger(__name__)

PORT_ENV = "COVEY_HUB_PORT"
PUBLIC_ENV = "COVEY_HUB_PUBLIC"
PUBLIC_PORT_ENV = "COVEY_HUB_PUBLIC_PORT"
BIND_ENV = "COVEY_HUB_BIND"
TLS_CERT_ENV = "COVEY_HUB_TLS_CERT"
TLS_KEY_ENV = "COVEY_HUB_TLS_KEY"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18650
TRANSITION_PORT = 18660
DEFAULT_PUBLIC_PORT = 18443
TRANSITION_PUBLIC_PORT = 18453
DEFAULT_BIND = "0.0.0.0"

HUB_DIR = "hub"
TLS_DIR = "tls"
BLOBS_DIR = "blobs"
AUTH_STORE_FILE = "auth-store.json"
VAPID_KEY_FILE = "vapid.pem"
PAIR_LOGIN_FILE = "pair-login.json"

_HOST_RE = re.compile(r"^(?=.{1,253}\Z)([A-Za-z0-9-]{1,63}\.)*[A-Za-z0-9-]{1,63}\Z")


@dataclass(frozen=True)
class HubConfig:
    """Validated deployment settings for one ``covey-hub`` instance."""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    public_names: tuple[str, ...] = ()
    public_port: int = DEFAULT_PUBLIC_PORT
    bind: str = DEFAULT_BIND
    tls_cert: str = ""
    tls_key: str = ""
    public_error: str = ""

    @property
    def public_enabled(self) -> bool:
        return bool(self.public_names)

    @property
    def own_tls_enabled(self) -> bool:
        return bool(self.tls_cert and self.tls_key)


def _parse_port(raw: object, default: int) -> int:
    text = str(raw or "").strip()
    if text.isascii() and text.isdigit():
        number = int(text)
        if 0 < number < 65536:
            return number
    return default


def valid_public_name(name: str) -> bool:
    """Whether ``name`` is a valid public host: an IPv4/IPv6 address (without brackets or zone) or domain name."""
    value = str(name)
    if ":" in value or value.replace(".", "").isdigit():
        if "%" in value:
            return False
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return False
        return True
    return bool(_HOST_RE.match(value))


def port_of(environ=None, default: int = DEFAULT_PORT) -> int:
    """Loopback HTTP port from ``COVEY_HUB_PORT`` (``default`` when unset or out of range)."""
    return _parse_port(cenv.get(PORT_ENV, "", environ), default)


def public_problem(environ=None) -> str:
    """Why ``COVEY_HUB_PUBLIC`` cannot enable the public HTTPS listener, or ``''`` when unset or valid."""
    text = str(cenv.get(PUBLIC_ENV, "", environ) or "").strip()
    if not text:
        return ""
    bad = [part for part in (item.strip() for item in text.split(",")) if not valid_public_name(part)]
    if not bad:
        return ""
    shown = "、".join(bad[:3])
    suffix = f" 等 {len(bad)} 项" if len(bad) > 3 else ""
    return f"公网地址不合法：{shown}{suffix}（只认 IPv4、不带方括号的 IPv6 或域名）"


def public_names(environ=None) -> tuple[str, ...]:
    """Validated public listener addresses from ``COVEY_HUB_PUBLIC`` in order without duplicates."""
    text = str(cenv.get(PUBLIC_ENV, "", environ) or "").strip()
    if not text or public_problem(environ):
        return ()
    return tuple(dict.fromkeys(part.strip() for part in text.split(",")))


def public_port_of(environ=None, default: int = DEFAULT_PUBLIC_PORT) -> int:
    """Public HTTPS port from ``COVEY_HUB_PUBLIC_PORT`` (``default`` when unset or out of range)."""
    return _parse_port(cenv.get(PUBLIC_PORT_ENV, "", environ), default)


def bind_of(environ=None) -> str:
    """Public listener bind address from ``COVEY_HUB_BIND`` (``DEFAULT_BIND`` when unset or invalid)."""
    text = str(cenv.get(BIND_ENV, "", environ) or "").strip()
    if not text:
        return DEFAULT_BIND
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        _LOG.warning("invalid %s=%r; falling back to %s", BIND_ENV, text, DEFAULT_BIND)
        return DEFAULT_BIND


def own_tls(environ=None) -> tuple[str, str]:
    """Owner-supplied ``(cert, key)`` PEM paths when both are absolute paths, else ``('', '')``."""
    cert = str(cenv.get(TLS_CERT_ENV, "", environ) or "").strip()
    key = str(cenv.get(TLS_KEY_ENV, "", environ) or "").strip()
    if cert and key and Path(cert).is_absolute() and Path(key).is_absolute():
        return (cert, key)
    return ("", "")


def url_host(name: str) -> str:
    """Format ``name`` as a URL host, bracketing bare IPv6 literals."""
    text = str(name)
    return f"[{text}]" if ":" in text else text


def hub_dir(data_home: str | Path) -> Path:
    """Directory under ``data_home`` holding hub-owned auth, VAPID and pairing files."""
    return Path(data_home) / HUB_DIR


def blobs_dir(data_home: str | Path) -> Path:
    """Directory under ``data_home`` storing binary media and upload blobs."""
    return Path(data_home) / BLOBS_DIR


def load_config(environ=None, default_port: int = DEFAULT_PORT,
                default_public_port: int = DEFAULT_PUBLIC_PORT) -> HubConfig:
    """Read and validate all hub deployment settings once at the process boundary."""
    cert, key = own_tls(environ)
    return HubConfig(
        host=DEFAULT_HOST,
        port=port_of(environ, default=default_port),
        public_names=public_names(environ),
        public_port=public_port_of(environ, default=default_public_port),
        bind=bind_of(environ),
        tls_cert=cert,
        tls_key=key,
        public_error=public_problem(environ),
    )
