"""Version constants and release source hashing for ``covey-hub`` hot handover.

``code_hash`` hashes every source module that runs inside the hub process so the Manager and Bridge
fallback watcher can detect when a release ships newer hub code and trigger a graceful UDS drain.
Standard library only.
"""
from __future__ import annotations

import functools
import hashlib
from pathlib import Path

from covey.hub import protocol

HUB_VERSION = 1
API_VERSION = protocol.API_VERSION
RELEASE = Path(__file__).resolve().parents[2]

SOURCES = (
    "hub/config.py",
    "hub/protocol.py",
    "hub/version.py",
    "hub/http_proto.py",
    "hub/ws_proto.py",
    "hub/auth_store.py",
    "hub/auth.py",
    "hub/passkey.py",
    "hub/webpush.py",
    "hub/state_bridge.py",
    "hub/ws_hub.py",
    "hub/browser_proxy.py",
    "hub/server.py",
    "service/hub_host.py",
)


@functools.lru_cache(maxsize=8)
def code_hash(release: Path = RELEASE, sources: tuple[str, ...] = SOURCES) -> str:
    """Short SHA-256 digest of the hub runtime modules inside ``release``."""
    root = Path(release) / "covey"
    digest = hashlib.sha256()
    for name in sources:
        digest.update(name.encode("utf-8") + b"\0" + (root / name).read_bytes())
    return digest.hexdigest()[:16]
