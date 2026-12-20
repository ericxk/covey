"""Claim-first cold recovery, cross-epoch manifest inheritance, legacy v1 adoption and orphan export."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import contextlib
from dataclasses import dataclass
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import urllib.parse
import uuid

from covey.state import db, fs, lease, place, version, wal_ship

HEAL_LIMIT = 2
HEAL_WINDOW = 600.0
SNAP_NAME_RE = re.compile(r"^snap-(\d+)-c(\d+)-seq(\d+)\.sqlite\.gz$")


@dataclass
class RecoveryOutcome:
    """Result of preparing the local SQLite database for a network-backed state directory."""

    database: db.Database
    auth_epoch: int
    wal_cycle: int
    base_snapshot: dict | None
    inherited_wal_segments: tuple[dict, ...]
    own_snapshot_published: bool
    pending_generation_publish: bool
    needs_initial_snapshot: bool
    truncated: bool
    source: str  # "replica" | "legacy_v1" | "fresh"


def _claim_epoch(item) -> int | None:
    if isinstance(item, int) and not isinstance(item, bool):
        return item
    if isinstance(item, tuple) and item and isinstance(item[0], int) and not isinstance(item[0], bool):
        return item[0]
    if isinstance(item, dict):
        val = item.get("epoch")
        return val if isinstance(val, int) and not isinstance(val, bool) else None
    val = getattr(item, "epoch", None)
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def is_valid_manifest(manifest, expected_epoch: int) -> bool:
    """Structural check for a candidate ``ep-<E>/manifest.json``."""
    if not isinstance(manifest, dict):
        return False
    if manifest.get("valid") is False:
        return False
    if manifest.get("epoch") != expected_epoch:
        return False
    gen = manifest.get("generation")
    if not isinstance(gen, str) or not gen:
        return False
    snap = manifest.get("base_snapshot")
    if not isinstance(snap, dict) or not isinstance(snap.get("path"), str) or not snap["path"]:
        return False
    if not isinstance(manifest.get("wal_segments", []), list):
        return False
    if not isinstance(manifest.get("inherited_wal_segments", []), list):
        return False
    return True


def pick_authority(
    claims_desc: Sequence,
    manifests_map: Mapping[int, dict | None],
) -> tuple[int | None, dict | None]:
    """Pure authority selection over descending epoch claims (shared with formal verification).

    Returns ``(epoch, manifest)`` for the highest epoch whose manifest exists and passes validation,
    or ``(None, None)`` when no valid authoritative manifest exists.
    """
    epochs: list[int] = []
    seen: set[int] = set()
    for item in claims_desc:
        ep = _claim_epoch(item)
        if ep is not None and ep not in seen:
            seen.add(ep)
            epochs.append(ep)
    epochs.sort(reverse=True)
    for ep in epochs:
        candidate = manifests_map.get(ep)
        if is_valid_manifest(candidate, ep):
            return ep, candidate
    return None, None


def load_manifests(epochs_dir: Path, claims_desc: Sequence[tuple[int, Path]]) -> dict[int, dict | None]:
    """Read ``ep-<E>/manifest.json`` for every epoch in ``claims_desc`` without crashing on malformed JSON."""
    manifests: dict[int, dict | None] = {}
    for ep, _ in claims_desc:
        path = lease.epoch_dir(epochs_dir, ep) / "manifest.json"
        try:
            manifests[ep] = place.load(path)
        except (OSError, ValueError):
            manifests[ep] = None
    return manifests


def resolve_epoch_artifact(epochs_dir: Path, rel_path: str) -> Path:
    """Resolve an ``epochs/``-relative path safely, rejecting absolute paths and traversal."""
    if not rel_path or os.path.isabs(rel_path):
        raise ValueError(f"artifact path must be relative to epochs/: {rel_path!r}")
    parts = Path(rel_path).parts
    if ".." in parts:
        raise ValueError(f"artifact path escapes epochs/: {rel_path!r}")
    return epochs_dir.joinpath(*parts)


def extract_verified_snapshot(epochs_dir: Path, snap_info: dict, dest_path: Path) -> bool:
    """Verify SHA-256, decompress ``snap_info`` to ``dest_path`` and verify ``PRAGMA integrity_check``."""
    rel_path = str(snap_info.get("path") or "")
    expected_gz_sha = str(snap_info.get("sha256") or "").lower()
    expected_raw_sha = str(snap_info.get("raw_sha256") or "").lower()
    try:
        gz_path = resolve_epoch_artifact(epochs_dir, rel_path)
    except ValueError:
        return False
    if not gz_path.is_file():
        return False

    sidecar = Path(f"{gz_path}.sha256")
    if sidecar.is_file():
        try:
            sidecar_sha = sidecar.read_text(encoding="ascii").strip().split()[0].lower()
        except (OSError, IndexError, UnicodeDecodeError):
            return False
        if expected_gz_sha and sidecar_sha != expected_gz_sha:
            return False
        if not expected_gz_sha:
            expected_gz_sha = sidecar_sha

    actual_gz_sha = wal_ship.sha256_file(gz_path)
    if expected_gz_sha and actual_gz_sha != expected_gz_sha:
        return False

    raw_digest = hashlib.sha256()
    try:
        with gzip.open(gz_path, "rb") as src, open(dest_path, "wb") as dst:
            while True:
                chunk = src.read(wal_ship.SNAP_CHUNK_BYTES)
                if not chunk:
                    break
                dst.write(chunk)
                raw_digest.update(chunk)
            dst.flush()
            os.fsync(dst.fileno())
    except (OSError, EOFError, ValueError):
        with contextlib.suppress(OSError):
            dest_path.unlink()
        return False

    if expected_raw_sha and raw_digest.hexdigest() != expected_raw_sha:
        with contextlib.suppress(OSError):
            dest_path.unlink()
        return False

    try:
        ok = wal_ship.verify_sqlite_integrity(dest_path, immutable=True)
    except sqlite3.Error:
        ok = False
    if not ok:
        for artifact in (dest_path, Path(f"{dest_path}-shm")):
            with contextlib.suppress(OSError):
                artifact.unlink()
    return ok


def replay_wal_segments(
    epochs_dir: Path,
    staging_db: Path,
    segments: Sequence[dict],
    log,
) -> tuple[int, bool]:
    """Replay WAL segments cycle-by-cycle, closing the SQLite connection and removing ``-wal/-shm`` after EVERY cycle."""
    by_cycle: dict[int, list[dict]] = {}
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        cycle = seg.get("cycle")
        if not isinstance(cycle, int) or isinstance(cycle, bool):
            continue
        by_cycle.setdefault(cycle, []).append(seg)

    max_cycle = 0
    truncated = False
    wal_file = Path(f"{staging_db}-wal")
    shm_file = Path(f"{staging_db}-shm")

    for cycle in sorted(by_cycle):
        max_cycle = max(max_cycle, cycle)
        cycle_segs = sorted(by_cycle[cycle], key=lambda s: int(s.get("seg_seq", 0)))
        assembled = bytearray()
        for seg in cycle_segs:
            rel = str(seg.get("path") or "")
            expected_gz_sha = str(seg.get("sha256") or "").lower()
            expected_raw_sha = str(seg.get("raw_sha256") or "").lower()
            try:
                seg_path = resolve_epoch_artifact(epochs_dir, rel)
                gz_bytes = seg_path.read_bytes()
            except (OSError, ValueError) as exc:
                log(f"wal segment missing/unreadable ({rel}): {exc}")
                truncated = True
                break
            if expected_gz_sha and hashlib.sha256(gz_bytes).hexdigest() != expected_gz_sha:
                log(f"wal segment gz sha256 mismatch ({rel})")
                truncated = True
                break
            try:
                raw_bytes = gzip.decompress(gz_bytes)
            except (OSError, EOFError, ValueError) as exc:
                log(f"wal segment decompress failed ({rel}): {exc}")
                truncated = True
                break
            if expected_raw_sha and hashlib.sha256(raw_bytes).hexdigest() != expected_raw_sha:
                log(f"wal segment raw sha256 mismatch ({rel})")
                truncated = True
                break
            assembled.extend(raw_bytes)

        if not assembled:
            if truncated:
                break
            continue

        clean, valid_end, frame_count, _ = wal_ship.verify_wal_bytes(bytes(assembled))
        if not clean:
            log(f"wal cycle {cycle} truncated at valid byte {valid_end}/{len(assembled)}")
            truncated = True
            if valid_end <= wal_ship.WAL_HEADER_SIZE or frame_count == 0:
                break
            wal_bytes = bytes(assembled[:valid_end])
        else:
            wal_bytes = bytes(assembled)

        with contextlib.suppress(FileNotFoundError):
            wal_file.unlink()
        with contextlib.suppress(FileNotFoundError):
            shm_file.unlink()
        wal_file.write_bytes(wal_bytes)

        # Open a brand-new connection per cycle, checkpoint TRUNCATE, then explicitly close and unlink -wal/-shm.
        conn = sqlite3.connect(str(staging_db), timeout=0, isolation_level=None)
        try:
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            conn.close()
        with contextlib.suppress(FileNotFoundError):
            wal_file.unlink()
        with contextlib.suppress(FileNotFoundError):
            shm_file.unlink()

        if truncated:
            break

    return max_cycle, truncated


def read_clean_local(local_dir: Path) -> dict | None:
    try:
        return place.load(Path(local_dir) / place.CLEAN_LOCAL)
    except (OSError, ValueError):
        return None


def mark_local_dirty(local_dir: Path, epoch: int, generation: str) -> None:
    with contextlib.suppress(OSError):
        place.save(
            Path(local_dir) / place.CLEAN_LOCAL,
            {"clean": False, "epoch": epoch, "generation": generation, "at": time.time()},
        )


def mark_local_clean(local_dir: Path, epoch: int, generation: str) -> None:
    with contextlib.suppress(OSError):
        place.save(
            Path(local_dir) / place.CLEAN_LOCAL,
            {"clean": True, "epoch": epoch, "generation": generation, "at": time.time()},
        )


def validate_local_db(local_db_path: Path, volatile: bool, was_clean: bool) -> bool:
    """Validate an existing local SQLite copy, enforcing WAL checksum + ``integrity_check`` on volatile unclean restarts."""
    if not local_db_path.is_file():
        return False
    wal_file = Path(f"{local_db_path}-wal")
    if (not was_clean) and volatile and wal_file.is_file():
        try:
            raw_wal = wal_file.read_bytes()
        except OSError:
            return False
        if raw_wal:
            ok, _, _, _ = wal_ship.verify_wal_bytes(raw_wal)
            if not ok:
                return False
    try:
        return wal_ship.verify_sqlite_integrity(local_db_path, immutable=not wal_file.exists())
    except sqlite3.Error:
        return False


def record_heal_attempt(lock_root: str | None, key: str, now: float | None = None) -> tuple[bool, int]:
    """Track network-tier local DB self-heal attempts in ``<lock_dir>/state-<key>.heal.json`` (max 2 per 10 min)."""
    current = time.time() if now is None else now
    path = place.heal_path(lock_root, key)
    try:
        doc = place.load(path) or {}
    except (OSError, ValueError):
        doc = {}
    attempts = [
        float(ts)
        for ts in (doc.get("attempts") if isinstance(doc.get("attempts"), list) else [])
        if isinstance(ts, (int, float)) and not isinstance(ts, bool) and (current - float(ts)) <= HEAL_WINDOW
    ]
    attempts.append(current)
    with contextlib.suppress(OSError):
        place.save(path, {"attempts": attempts})
    return len(attempts) <= HEAL_LIMIT, len(attempts)


def dump_orphan_db(conn: sqlite3.Connection, local_dir: Path, epoch: int, log) -> tuple[Path, Path]:
    """Export a standalone openable orphan SQLite backup plus ``.changes.jsonl`` upon fencing (exit 78)."""
    orphan_dir = Path(local_dir) / place.ORPHANED
    place.ensure_private_dir(orphan_dir, allow_unsticky_parent=(orphan_dir.parts[:2] == ("/", "tmp")))
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"  # taste: ignore[TASTE017]
    sqlite_dest = orphan_dir / f"ep-{epoch:08d}-{stamp}.sqlite"
    changes_dest = orphan_dir / f"ep-{epoch:08d}-{stamp}.changes.jsonl"

    dst = sqlite3.connect(str(sqlite_dest), timeout=0)
    try:
        conn.backup(dst)
        dst.commit()
    finally:
        dst.close()
    os.chmod(sqlite_dest, 0o600)

    lines: list[str] = []
    with contextlib.suppress(sqlite3.Error):
        rows = conn.execute(
            "SELECT seq, entity_type, entity_id, op, revision, quiet, payload_json, ts "
            "FROM changes ORDER BY seq ASC"
        ).fetchall()
        for seq, entity_type, entity_id, op, revision, quiet, payload_json, ts in rows:
            lines.append(
                json.dumps(
                    {
                        "seq": seq,
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "op": op,
                        "revision": revision,
                        "quiet": quiet,
                        "payload_json": payload_json,
                        "ts": ts,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
    place.save_atomic_bytes(changes_dest, ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8"))
    log(f"exported fenced orphan database to {sqlite_dest} ({len(lines)} changes)")
    return sqlite_dest, changes_dest


def finalize_legacy_state(state_folder: Path, generation: str, log) -> bool:
    """Idempotent startup cleanup on network tier: best-effort ``meta.json=2`` plus archive leftover v1 DB/WAL."""
    meta_synced = True
    meta_doc = {"schema_version": version.SCHEMA_VERSION, "generation": generation}
    meta_path = state_folder / place.META
    try:
        same = place.load(meta_path) == meta_doc
    except (OSError, ValueError):
        same = False
    if not same:
        try:
            place.save(meta_path, meta_doc)
        except OSError as exc:
            log(f"deferred {place.META} sync on network disk: {exc}")
            meta_synced = False

    for name in (place.DATABASE, f"{place.DATABASE}-wal", f"{place.DATABASE}-shm"):
        legacy = state_folder / name
        archived = state_folder / f"{name}.v1-archived"
        if legacy.is_file():
            try:
                if not archived.exists():
                    os.replace(legacy, archived)
                else:
                    backup_alt = state_folder / f"{name}.v1-archived.{int(time.time())}"
                    os.replace(legacy, backup_alt)
            except OSError as exc:
                log(f"deferred archiving legacy {legacy.name}: {exc}")
    return meta_synced


def _prepare_staged_db(
    staging_db: Path,
    target_epoch: int,
    mint_new_generation: bool,
    base_generation: str = "",
) -> dict[str, str]:
    """Run ``db.migrate``, update epoch/generation and TRUNCATE WAL to zero bytes before atomic replace."""
    conn = sqlite3.connect(str(staging_db), timeout=0, isolation_level=None)
    try:
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA mmap_size=0")
        meta = db.migrate(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if mint_new_generation:
                meta["generation"] = uuid.uuid4().hex
            elif base_generation:
                meta["generation"] = base_generation
            if target_epoch > 0:
                meta["epoch"] = str(max(int(meta.get("epoch", "1")), target_epoch))
            conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", sorted(meta.items()))
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise db.Fatal("corrupt", f"integrity_check failed on staged recovery db {staging_db}")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            Path(f"{staging_db}{suffix}").unlink()
    return meta


def _install_staged_db(staging_db: Path, local_dir: Path) -> None:
    local_db = local_dir / place.DATABASE
    for stale in (Path(f"{local_db}-wal"), Path(f"{local_db}-shm"), local_dir / place.SHIP_STATE):
        with contextlib.suppress(FileNotFoundError):
            stale.unlink()
    os.replace(staging_db, local_db)
    place.fsync_dir(local_dir)


def _adopt_legacy_v1_to_local(state_folder: Path, local_dir: Path, target_epoch: int, log) -> tuple[dict[str, str], bool]:
    """Copy legacy v1 ``covey.sqlite`` and coexisting ``-wal`` to local staging, checkpoint, migrate to v2 and install."""
    legacy_db = state_folder / place.DATABASE
    legacy_wal = state_folder / f"{place.DATABASE}-wal"
    staging_db = local_dir / "recover.sqlite"
    staging_wal = Path(f"{staging_db}-wal")
    staging_shm = Path(f"{staging_db}-shm")
    for stale in (staging_db, staging_wal, staging_shm):
        with contextlib.suppress(FileNotFoundError):
            stale.unlink()

    shutil.copy2(legacy_db, staging_db)
    if legacy_wal.is_file():
        shutil.copy2(legacy_wal, staging_wal)

    # Fold legacy -wal into staging_db first, then verify integrity and migrate to schema v2.
    conn = sqlite3.connect(str(staging_db), timeout=0, isolation_level=None)
    try:
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        conn.close()
    for stale in (staging_wal, staging_shm):
        with contextlib.suppress(FileNotFoundError):
            stale.unlink()

    meta = _prepare_staged_db(staging_db, target_epoch=target_epoch, mint_new_generation=False)
    _install_staged_db(staging_db, local_dir)
    log(f"adopted legacy v1 database from {state_folder} into local tiered db (epoch={meta['epoch']})")
    return meta, True


def _try_recover_from_manifests(
    epochs_dir: Path,
    claims_desc: list[tuple[int, Path]],
    manifests: dict[int, dict | None],
    local_dir: Path,
    target_epoch: int,
    log,
) -> tuple[int, dict, int, bool, bool] | None:
    """Try recovering from valid manifests in descending epoch order, falling back on corrupt snapshots."""
    remaining = list(claims_desc)
    staging_db = local_dir / "recover.sqlite"

    while remaining:
        auth_epoch, manifest = pick_authority(remaining, manifests)
        if auth_epoch is None or manifest is None:
            return None
        remaining = [(ep, p) for ep, p in remaining if ep < auth_epoch]

        snap_info = manifest["base_snapshot"]
        for stale in (staging_db, Path(f"{staging_db}-wal"), Path(f"{staging_db}-shm")):
            with contextlib.suppress(FileNotFoundError):
                stale.unlink()

        used_fallback_snap = False
        if not extract_verified_snapshot(epochs_dir, snap_info, staging_db):
            # Try older snapshots inside ep-<auth_epoch>/snapshots/ before falling back to lower epochs.
            snaps_dir = lease.epoch_dir(epochs_dir, auth_epoch) / "snapshots"
            recovered_snap = False
            if snaps_dir.is_dir():
                for candidate in sorted(snaps_dir.glob("snap-*.sqlite.gz"), key=lambda p: p.name, reverse=True):
                    cand_rel = f"ep-{auth_epoch:08d}/snapshots/{candidate.name}"
                    if cand_rel == snap_info.get("path"):
                        continue
                    if extract_verified_snapshot(epochs_dir, {"path": cand_rel}, staging_db):
                        parsed = SNAP_NAME_RE.match(candidate.name)
                        cand_snap_seq = int(parsed.group(1)) if parsed else 0
                        cand_base_cycle = int(parsed.group(2)) if parsed else 0
                        cand_base_seq = int(parsed.group(3)) if parsed else 0
                        snap_info = {
                            "path": cand_rel,
                            "sha256": wal_ship.sha256_file(candidate),
                            "snap_seq": cand_snap_seq,
                            "base_cycle": cand_base_cycle,
                            "base_seq": cand_base_seq,
                            "source_epoch": auth_epoch,
                        }
                        used_fallback_snap = True
                        recovered_snap = True
                        break
            if not recovered_snap:
                log(f"authority ep-{auth_epoch:08d} snapshot verification failed; trying older epoch")
                continue

        all_segments = list(manifest.get("inherited_wal_segments", [])) + list(manifest.get("wal_segments", []))
        max_cycle = int(snap_info.get("base_cycle") or 0)
        truncated = used_fallback_snap
        if not used_fallback_snap and all_segments:
            replayed_cycle, seg_truncated = replay_wal_segments(epochs_dir, staging_db, all_segments, log)
            max_cycle = max(max_cycle, replayed_cycle)
            truncated = truncated or seg_truncated

        clean_shutdown = bool(manifest.get("clean_shutdown", False))
        mint_gen = (not clean_shutdown) or truncated
        base_gen = str(manifest.get("generation") or "")
        try:
            _prepare_staged_db(
                staging_db,
                target_epoch=target_epoch,
                mint_new_generation=mint_gen,
                base_generation=base_gen,
            )
        except (sqlite3.Error, db.Fatal) as exc:
            log(f"recovered staging db from ep-{auth_epoch:08d} failed integrity/migrate: {exc}")
            continue

        _install_staged_db(staging_db, local_dir)
        pending_gen = mint_gen or bool(manifest.get("pending_generation_publish", False))
        resolved_manifest = dict(manifest)
        resolved_manifest["base_snapshot"] = snap_info
        if used_fallback_snap:
            resolved_manifest["inherited_wal_segments"] = []
            resolved_manifest["wal_segments"] = []
        return auth_epoch, resolved_manifest, max_cycle, truncated, pending_gen

    return None


def _read_local_meta(local_db: Path) -> dict[str, str] | None:
    resolved = local_db.resolve()
    encoded = urllib.parse.quote(os.fspath(resolved), safe="/")
    uri = f"file:{encoded}?mode=ro&immutable=1" if not Path(f"{resolved}-wal").exists() else f"file:{encoded}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=0)
        try:
            return dict(conn.execute("SELECT k, v FROM meta").fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _max_manifest_cycle(manifest: dict | None) -> int:
    if not isinstance(manifest, dict):
        return 0
    snap = manifest.get("base_snapshot")
    highest = int(snap.get("base_cycle") or 0) if isinstance(snap, dict) else 0
    for key in ("inherited_wal_segments", "wal_segments"):
        for seg in manifest.get(key, []) or ():
            if isinstance(seg, dict) and isinstance(seg.get("cycle"), int) and not isinstance(seg.get("cycle"), bool):
                highest = max(highest, seg["cycle"])
    return highest


def recover_network_db(
    state_dir: Path,
    local_dir: Path,
    lock_root: str | None,
    key: str,
    claimed: bool,
    target_epoch: int,
    log,
) -> RecoveryOutcome:
    """Prepare the local SQLite database for a network-backed state directory following claim-first recovery order."""
    state_folder = place.folder(state_dir)
    epochs = place.epochs_dir(state_dir)
    local_dir = Path(local_dir)
    place.ensure_private_dir(local_dir, allow_unsticky_parent=(local_dir.parts[:2] == ("/", "tmp")))
    local_db = local_dir / place.DATABASE

    local_fs = fs.inspect(local_dir)
    clean_record = read_clean_local(local_dir)
    was_clean = bool(clean_record and clean_record.get("clean") is True)
    ship_state = None
    with contextlib.suppress(OSError, ValueError):
        ship_state = place.load(local_dir / place.SHIP_STATE)

    local_valid = False
    local_meta: dict[str, str] = {}
    if local_db.is_file():
        if validate_local_db(local_db, local_fs.volatile, was_clean):
            meta_found = _read_local_meta(local_db)
            if meta_found is not None:
                local_valid = True
                local_meta = meta_found
        if not local_valid:
            log(f"local database at {local_db} failed startup validation (volatile={local_fs.volatile}, clean={was_clean})")
            allowed, count = record_heal_attempt(lock_root, key)
            if not allowed:
                raise db.Fatal("corrupt", f"local database damaged {count} times within {int(HEAL_WINDOW)}s")
            for stale in (local_db, Path(f"{local_db}-wal"), Path(f"{local_db}-shm"), local_dir / place.SHIP_STATE):
                with contextlib.suppress(FileNotFoundError):
                    stale.unlink()

    all_claims = lease.list_claims(epochs)
    prior_claims = [(ep, p) for ep, p in all_claims if (not claimed or ep < target_epoch)]
    manifests = load_manifests(epochs, prior_claims)
    highest_prior_claim = prior_claims[0][0] if prior_claims else 0
    auth_ep_preview, auth_manifest_preview = pick_authority(prior_claims, manifests)

    # Identify the lease epoch & generation of an intact local copy from ship_state / clean_local records.
    local_lease_epoch = 0
    local_gen = ""
    local_wal_cycle = 1
    db_gen = local_meta.get("generation", "")
    if local_valid and db_gen:
        if (
            isinstance(ship_state, dict)
            and isinstance(ship_state.get("epoch"), int)
            and not isinstance(ship_state.get("epoch"), bool)
            and ship_state.get("generation") == db_gen
        ):
            local_lease_epoch = int(ship_state["epoch"])
            local_gen = db_gen
            if isinstance(ship_state.get("wal_cycle"), int) and not isinstance(ship_state.get("wal_cycle"), bool):
                local_wal_cycle = max(1, int(ship_state["wal_cycle"]))
        elif (
            isinstance(clean_record, dict)
            and isinstance(clean_record.get("epoch"), int)
            and not isinstance(clean_record.get("epoch"), bool)
            and clean_record.get("generation") == db_gen
        ):
            local_lease_epoch = int(clean_record["epoch"])
            local_gen = db_gen

    # Case 0: same-host restart after unclean/degraded_quota stop with no intervening peer epoch -> preserve unshipped local writes.
    lineage_matches = (
        auth_manifest_preview is None
        or auth_ep_preview is None
        or auth_ep_preview < local_lease_epoch
        or auth_manifest_preview.get("generation") == local_gen
    )
    if local_valid and (not was_clean) and local_lease_epoch > 0 and local_lease_epoch == highest_prior_claim and lineage_matches:
        _prepare_staged_db(
            local_db,
            target_epoch=target_epoch if claimed else 0,
            mint_new_generation=False,
            base_generation=local_gen,
        )
        with contextlib.suppress(FileNotFoundError):
            (local_dir / place.SHIP_STATE).unlink()
        place.fsync_dir(local_dir)
        database = db.open_database(local_dir, tiered=True, skip_migrate=True)
        mark_local_dirty(local_dir, target_epoch if claimed else local_lease_epoch, database.generation)
        next_cycle = max(local_wal_cycle, _max_manifest_cycle(auth_manifest_preview)) + 1
        log(f"resumed intact unshipped local database from ep-{local_lease_epoch:08d} (next_cycle={next_cycle})")
        return RecoveryOutcome(
            database=database,
            auth_epoch=auth_ep_preview or 0,
            wal_cycle=next_cycle,
            base_snapshot=None,
            inherited_wal_segments=(),
            own_snapshot_published=False,
            pending_generation_publish=False,
            needs_initial_snapshot=True,
            truncated=False,
            source="local_resume",
        )

    # If a peer legally advanced past our unshipped local copy, archive the local copy to orphaned/ before cold recovery overwrites it.
    if local_valid and (not was_clean) and local_lease_epoch > 0 and highest_prior_claim > local_lease_epoch:
        try:
            ro_uri = f"file:{urllib.parse.quote(os.fspath(local_db.resolve()), safe='/')}?mode=ro"
            stale_conn = sqlite3.connect(ro_uri, uri=True, timeout=0)
            try:
                dump_orphan_db(stale_conn, local_dir, local_lease_epoch, log)
            finally:
                stale_conn.close()
        except (OSError, sqlite3.Error) as exc:
            log(f"failed to archive superseded unshipped local db ep-{local_lease_epoch:08d}: {exc}")

    # Case 1: authoritative replica exists under epochs/.
    recovered = _try_recover_from_manifests(epochs, prior_claims, manifests, local_dir, target_epoch if claimed else 0, log)
    if recovered is not None:
        auth_epoch, auth_manifest, max_cycle, truncated, pending_gen = recovered
        database = db.open_database(local_dir, tiered=True, skip_migrate=True)
        mark_local_dirty(local_dir, target_epoch if claimed else auth_epoch, database.generation)
        inherited = tuple(
            list(auth_manifest.get("inherited_wal_segments", [])) + list(auth_manifest.get("wal_segments", []))
        )
        return RecoveryOutcome(
            database=database,
            auth_epoch=auth_epoch,
            wal_cycle=max_cycle + 1,
            base_snapshot=dict(auth_manifest["base_snapshot"]),
            inherited_wal_segments=inherited,
            own_snapshot_published=False,
            pending_generation_publish=pending_gen,
            needs_initial_snapshot=True,
            truncated=truncated,
            source="replica",
        )

    # Case 2: no valid manifest in epochs/, but legacy v1 covey.sqlite exists on network disk -> adopt and upgrade.
    if (state_folder / place.DATABASE).is_file():
        _adopt_legacy_v1_to_local(state_folder, local_dir, target_epoch if claimed else 0, log)
        database = db.open_database(local_dir, tiered=True, skip_migrate=True)
        mark_local_dirty(local_dir, target_epoch if claimed else 0, database.generation)
        return RecoveryOutcome(
            database=database,
            auth_epoch=0,
            wal_cycle=1,
            base_snapshot=None,
            inherited_wal_segments=(),
            own_snapshot_published=False,
            pending_generation_publish=False,
            needs_initial_snapshot=True,
            truncated=False,
            source="legacy_v1",
        )

    # Case 3: brand-new network-backed database.
    staging_db = local_dir / "recover.sqlite"
    for stale in (staging_db, Path(f"{staging_db}-wal"), Path(f"{staging_db}-shm")):
        with contextlib.suppress(FileNotFoundError):
            stale.unlink()
    _prepare_staged_db(staging_db, target_epoch=target_epoch if claimed else 1, mint_new_generation=False)
    _install_staged_db(staging_db, local_dir)
    database = db.open_database(local_dir, tiered=True, skip_migrate=True)
    mark_local_dirty(local_dir, target_epoch if claimed else 0, database.generation)
    return RecoveryOutcome(
        database=database,
        auth_epoch=0,
        wal_cycle=1,
        base_snapshot=None,
        inherited_wal_segments=(),
        own_snapshot_published=False,
        pending_generation_publish=False,
        needs_initial_snapshot=True,
        truncated=False,
        source="fresh",
    )
