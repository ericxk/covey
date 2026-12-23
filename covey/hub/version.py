"""Version constants and release source hashing for ``covey-hub`` hot handover.

``code_hash`` hashes every source module that runs inside the hub process so the Manager and Bridge
fallback watcher can detect when a release ships newer hub code and trigger a graceful UDS drain.
Standard library only.
"""
from __future__ import annotations

import ast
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
    "hub/read_views.py",
    "hub/page_inbox.py",
    "hub/browser_proxy.py",
    "hub/server.py",
    "service/hub_host.py",
    "state/wire.py",
    "state/place.py",
    "core/browser_client.py",
    "core/task_stop.py",
    "core/run_dir.py",
    "core/process.py",
    "core/butler.py",
    "core/butler_tracks.py",
    "core/topics.py",
    "core/local_paths.py",
    "core/file_lock.py",
    "core/env.py",
    "core/extensions.py",
    "service/web_selfhost.py",
)


def release_spec(release: Path = RELEASE) -> tuple[int, tuple[str, ...]]:
    """Read ``(HUB_VERSION, SOURCES)`` statically from ``release``'s own ``covey/hub/version.py`` without importing it."""
    version_file = Path(release) / "covey" / "hub" / "version.py"
    try:
        tree = ast.parse(version_file.read_text(encoding="utf-8"), filename=str(version_file))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return (0, ())

    hub_ver = 0
    found_sources: tuple[str, ...] = ()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            targets = [node.target.id]
            value_node = node.value
        else:
            continue
        for target in targets:
            if target not in ("HUB_VERSION", "SOURCES"):
                continue
            try:
                val = ast.literal_eval(value_node)
            except (ValueError, SyntaxError):
                continue
            if target == "HUB_VERSION" and type(val) is int and val >= 0:
                hub_ver = val
            elif target == "SOURCES" and isinstance(val, (tuple, list)):
                cleaned: list[str] = []
                for item in val:
                    if isinstance(item, str) and item and not item.startswith("/") and "\\" not in item and ".." not in Path(item).parts:
                        cleaned.append(item)
                found_sources = tuple(cleaned)
    return (hub_ver, found_sources)


def code_hash(release: Path = RELEASE, sources: tuple[str, ...] | None = None) -> str:
    """Short SHA-256 digest of the hub runtime modules (and optional ``web/dist-v2``) inside ``release``."""
    rel = Path(release)
    if sources is None:
        _, target_sources = release_spec(rel)
        if not target_sources:
            target_sources = SOURCES
    else:
        target_sources = sources

    root = rel / "covey"
    digest = hashlib.sha256()
    for name in target_sources:
        digest.update(name.encode("utf-8") + b"\0" + (root / name).read_bytes())

    dist_dir = rel / "web" / "dist-v2"
    if dist_dir.is_dir():
        for asset in sorted(dist_dir.rglob("*")):
            if asset.is_file() and not asset.is_symlink():
                rel_asset = asset.relative_to(dist_dir).as_posix()
                digest.update(b"dist:" + rel_asset.encode("utf-8") + b"\0" + asset.read_bytes())
    return digest.hexdigest()[:16]
