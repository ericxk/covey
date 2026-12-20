"""Chained-checksum WAL shipping, cycle-boundary truncation and short-window snapshot freezing."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import gzip
import hashlib
import os
from pathlib import Path
import sqlite3
import struct
import threading
import time
import urllib.parse

from covey.state import lease, place, version

WAL_HEADER_SIZE = 32
WAL_FRAME_HEADER_SIZE = 24
WAL_MAGIC_LE = 0x377F0682
WAL_MAGIC_BE = 0x377F0683
WAL_HEADER_STRUCT = struct.Struct(">IIIIIIII")
WAL_FRAME_STRUCT = struct.Struct(">IIIIII")

SHIP_INTERVAL = 1.0
SHIP_BATCH_BYTES = 512 * 1024
SHIP_CATCHUP_MAX_BYTES = 4 * 1024 * 1024
QUOTA_RETRY_CAP = 10.0
WAL_BACKLOG_WARN_BYTES = 1 * 1024 * 1024 * 1024
LOCAL_LOW_SPACE_BYTES = 2 * 1024 * 1024 * 1024
GZIP_LEVEL = 1
SNAP_CHUNK_BYTES = 1 * 1024 * 1024
FLUSH_BUDGET = 8.0
TRUNCATE_IDLE = 60.0
TRUNCATE_BYTES = 16 * 1024 * 1024
SNAPSHOT_KEEP = 3


@dataclass(frozen=True)
class WalHeader:
    """Parsed 32-byte SQLite WAL header."""

    magic: int
    fmt: int
    page_size: int
    ckpt_seq: int
    salt1: int
    salt2: int
    cksum1: int
    cksum2: int
    big_endian: bool


@dataclass(frozen=True)
class ValidWalScan:
    """Contiguous checksum-verified frames scanned from a live ``-wal`` file."""

    end_offset: int
    frame_count: int
    end_cksum1: int
    end_cksum2: int
    last_db_size: int
    stopped_invalid: bool


def wal_checksum(data: bytes, s0: int, s1: int, big_endian: bool) -> tuple[int, int]:
    """SQLite cumulative WAL checksum over an 8-byte-aligned byte sequence."""
    if len(data) % 8 != 0:
        raise ValueError(f"WAL checksum input must be 8-byte aligned, got {len(data)}")
    word_fmt = ">II" if big_endian else "<II"
    for x0, x1 in struct.iter_unpack(word_fmt, data):
        s0 = (s0 + x0 + s1) & 0xFFFFFFFF
        s1 = (s1 + x1 + s0) & 0xFFFFFFFF
    return s0, s1


def parse_wal_header(raw: bytes) -> WalHeader:
    """Validate and parse the 32-byte SQLite WAL header."""
    if len(raw) < WAL_HEADER_SIZE:
        raise ValueError(f"WAL header too short: {len(raw)} bytes")
    magic, fmt, page_size, ckpt_seq, salt1, salt2, cksum1, cksum2 = WAL_HEADER_STRUCT.unpack_from(raw, 0)
    if magic == WAL_MAGIC_LE:
        big_endian = False
    elif magic == WAL_MAGIC_BE:
        big_endian = True
    else:
        raise ValueError(f"unknown WAL magic: {magic:#x}")
    if page_size < 512 or page_size > 65536 or (page_size & (page_size - 1)) != 0:
        raise ValueError(f"invalid WAL page_size: {page_size}")
    expected_c0, expected_c1 = wal_checksum(raw[0 : WAL_HEADER_SIZE - 8], 0, 0, big_endian)
    if (expected_c0, expected_c1) != (cksum1, cksum2):
        raise ValueError("WAL header checksum mismatch")
    return WalHeader(
        magic=magic,
        fmt=fmt,
        page_size=page_size,
        ckpt_seq=ckpt_seq,
        salt1=salt1,
        salt2=salt2,
        cksum1=cksum1,
        cksum2=cksum2,
        big_endian=big_endian,
    )


def scan_valid_wal_frames(
    raw: bytes,
    header: WalHeader,
    start_offset: int,
    prev_c0: int,
    prev_c1: int,
    max_bytes: int = SHIP_CATCHUP_MAX_BYTES,
) -> ValidWalScan:
    """Validate WAL frames sequentially from ``start_offset`` using chained ``(cksum1, cksum2)`` checksums.

    Stops immediately upon a partial frame, salt mismatch or checksum failure so dirty/half-written frames
    never enter the replica stream. Prefers ending on the last committed frame (``db_size > 0``) unless a
    single transaction exceeds ``max_bytes``.
    """
    frame_size = WAL_FRAME_HEADER_SIZE + header.page_size
    offset = start_offset
    c0, c1 = prev_c0, prev_c1
    frames = 0
    commit_offset = start_offset
    commit_frames = 0
    commit_c0, commit_c1 = prev_c0, prev_c1
    commit_db_size = 0
    stopped_invalid = False
    limit_offset = min(len(raw), start_offset + max(max_bytes, frame_size))

    while offset + frame_size <= limit_offset:
        pgno, db_size, f_salt1, f_salt2, f_c0, f_c1 = WAL_FRAME_STRUCT.unpack_from(raw, offset)
        if pgno == 0 or f_salt1 != header.salt1 or f_salt2 != header.salt2:
            stopped_invalid = True
            break
        n0, n1 = wal_checksum(raw[offset : offset + 8], c0, c1, header.big_endian)
        page_start = offset + WAL_FRAME_HEADER_SIZE
        n0, n1 = wal_checksum(raw[page_start : page_start + header.page_size], n0, n1, header.big_endian)
        if (n0, n1) != (f_c0, f_c1):
            stopped_invalid = True
            break
        c0, c1 = n0, n1
        offset += frame_size
        frames += 1
        if db_size > 0:
            commit_offset = offset
            commit_frames = frames
            commit_c0, commit_c1 = c0, c1
            commit_db_size = db_size

    if commit_frames > 0:
        return ValidWalScan(
            end_offset=commit_offset,
            frame_count=commit_frames,
            end_cksum1=commit_c0,
            end_cksum2=commit_c1,
            last_db_size=commit_db_size,
            stopped_invalid=stopped_invalid,
        )
    # Only emit uncommitted frames when a single transaction exceeds max_bytes; otherwise wait for its commit.
    if frames > 0 and (offset - start_offset) >= max_bytes and not stopped_invalid:
        return ValidWalScan(
            end_offset=offset,
            frame_count=frames,
            end_cksum1=c0,
            end_cksum2=c1,
            last_db_size=0,
            stopped_invalid=False,
        )
    return ValidWalScan(
        end_offset=start_offset,
        frame_count=0,
        end_cksum1=prev_c0,
        end_cksum2=prev_c1,
        last_db_size=0,
        stopped_invalid=stopped_invalid,
    )


def verify_wal_bytes(raw: bytes) -> tuple[bool, int, int, tuple[int, int]]:
    """Verify a complete ``-wal`` byte image; returns ``(ok, valid_end_offset, frame_count, (c0, c1))``."""
    if not raw:
        return True, 0, 0, (0, 0)
    try:
        header = parse_wal_header(raw)
    except ValueError:
        return False, 0, 0, (0, 0)
    scan = scan_valid_wal_frames(raw, header, WAL_HEADER_SIZE, header.cksum1, header.cksum2, max_bytes=len(raw))
    clean = (not scan.stopped_invalid) and scan.end_offset == len(raw)
    return clean, scan.end_offset, scan.frame_count, (scan.end_cksum1, scan.end_cksum2)


def decide_checkpoint(
    shipped_offset: int,
    wal_end_offset: int,
    wal_bytes: int,
    idle_s: float,
    snapshot_pin: bool,
) -> str:
    """Pure decision function for cycle-boundary WAL truncation (shared with formal verification).

    Never allows truncation while ``snapshot_pin`` is active or unshipped frames remain (``shipped_offset < wal_end_offset``).
    Returns ``"truncate"`` or ``"none"``.
    """
    if snapshot_pin:
        return "none"
    if wal_end_offset < 0 or shipped_offset < wal_end_offset:
        return "none"
    if wal_bytes <= 0:
        return "none"
    if wal_bytes >= TRUNCATE_BYTES or idle_s >= TRUNCATE_IDLE:
        return "truncate"
    return "none"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(SNAP_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_sqlite_integrity(path: Path, immutable: bool | None = None) -> bool:
    """Run full ``PRAGMA integrity_check`` on ``path`` in read-only mode (auto-immutable when no ``-wal`` exists)."""
    resolved = Path(path).resolve()
    use_immutable = (not Path(f"{resolved}-wal").exists()) if immutable is None else bool(immutable)
    encoded = urllib.parse.quote(os.fspath(resolved), safe="/")
    uri = f"file:{encoded}?mode=ro&immutable=1" if use_immutable else f"file:{encoded}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=0)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        return rows == [("ok",)]
    finally:
        conn.close()


class WalShipper:
    """Ships checksum-verified WAL segments and cycle-boundary frozen snapshots into an immutable epoch directory."""

    def __init__(
        self,
        local_dir: Path,
        epochs_dir: Path,
        epoch: int,
        generation: str,
        log,
        wal_cycle: int = 1,
        base_snapshot: dict | None = None,
        inherited_wal_segments: list[dict] | None = None,
        own_snapshot_published: bool = False,
        pending_generation_publish: bool = False,
    ):
        self.local_dir = Path(local_dir)
        self.local_db_path = self.local_dir / place.DATABASE
        self.wal_path = Path(f"{self.local_db_path}-wal")
        self.epochs_dir = Path(epochs_dir)
        self.log = log
        # Strict lock order: _ship_lock -> _manifest_lock -> wal_rotate_lock; _snap_lock is leaf-only.
        self._ship_lock = threading.Lock()
        self.wal_rotate_lock = threading.Lock()
        self._manifest_lock = threading.Lock()
        self._snap_lock = threading.Lock()
        self._closed_for_shipping = False

        self.epoch = epoch
        self.generation = generation
        self.wal_cycle = max(1, wal_cycle)
        self.shipped_offset = 0
        self.frame_count = 0
        self.seg_seq = 0
        self.snap_seq = 0
        self.awaiting_wal_header = True
        self.wal_header: WalHeader | None = None
        self.last_cksum: tuple[int, int] = (0, 0)
        self.needs_resync_snapshot = False
        self.snapshot_pin = False
        self.snapshot_in_flight = False
        self.cancel_snapshot = threading.Event()
        self.manifest_pending = False

        self.base_snapshot: dict | None = dict(base_snapshot) if base_snapshot else None
        self.inherited_wal_segments: list[dict] = list(inherited_wal_segments or ())
        self.wal_segments: list[dict] = []
        self.own_snapshot_published = own_snapshot_published
        self.pending_generation_publish = pending_generation_publish

    def _epoch_rel(self, *parts: str) -> str:
        return "/".join((f"ep-{self.epoch:08d}", *parts))

    def _manifest_path(self) -> Path:
        return lease.epoch_dir(self.epochs_dir, self.epoch) / "manifest.json"

    def _build_manifest_locked(self, clean_shutdown: bool = False) -> dict:
        return {
            "version": 2,
            "epoch": self.epoch,
            "generation": self.generation,
            "schema_version": version.SCHEMA_VERSION,
            "clean_shutdown": clean_shutdown,
            "pending_generation_publish": self.pending_generation_publish,
            "base_snapshot": self.base_snapshot,
            "inherited_wal_segments": list(self.inherited_wal_segments),
            "wal_segments": list(self.wal_segments),
            "own_snapshot_published": self.own_snapshot_published,
            "updated_at": time.time(),
        }

    def write_manifest(self, clean_shutdown: bool = False) -> dict:
        """Atomically persist ``epochs/ep-<E>/manifest.json`` with all artifact paths relative to ``epochs/``."""
        with self._manifest_lock:
            doc = self._build_manifest_locked(clean_shutdown=clean_shutdown)
            ep_dir = lease.epoch_dir(self.epochs_dir, self.epoch)
            place.ensure_dir_synced(ep_dir)
            place.save(ep_dir / "manifest.json", doc)
            self.manifest_pending = False
            return doc

    def _save_ship_state_locked(self) -> None:
        state = {
            "epoch": self.epoch,
            "generation": self.generation,
            "wal_cycle": self.wal_cycle,
            "shipped_offset": self.shipped_offset,
            "frame_count": self.frame_count,
            "seg_seq": self.seg_seq,
            "awaiting_wal_header": self.awaiting_wal_header,
            "salt1": self.wal_header.salt1 if self.wal_header else 0,
            "salt2": self.wal_header.salt2 if self.wal_header else 0,
            "cksum1": self.last_cksum[0],
            "cksum2": self.last_cksum[1],
            "needs_resync_snapshot": self.needs_resync_snapshot,
            "updated_at": time.time(),
        }
        with contextlib.suppress(OSError):
            place.save(self.local_dir / place.SHIP_STATE, state)

    def check_ship_state_continuity(self) -> bool:
        """Verify local ``-wal`` still chains cleanly with persisted ``ship_state.json`` (needed on Python < 3.12)."""
        saved = None
        with contextlib.suppress(OSError, ValueError):
            saved = place.load(self.local_dir / place.SHIP_STATE)
        if not saved:
            return True
        if saved.get("generation") != self.generation:
            self.needs_resync_snapshot = True
            return False
        try:
            wal_size = self.wal_path.stat().st_size
        except FileNotFoundError:
            return saved.get("shipped_offset", 0) == 0
        if wal_size == 0:
            return saved.get("shipped_offset", 0) == 0
        if wal_size < WAL_HEADER_SIZE:
            self.needs_resync_snapshot = True
            return False
        try:
            with open(self.wal_path, "rb") as handle:
                hdr_bytes = handle.read(WAL_HEADER_SIZE)
        except OSError:
            self.needs_resync_snapshot = True
            return False
        try:
            header = parse_wal_header(hdr_bytes)
        except ValueError:
            self.needs_resync_snapshot = True
            return False
        if saved.get("awaiting_wal_header"):
            return True
        if header.salt1 != saved.get("salt1") or header.salt2 != saved.get("salt2"):
            self.needs_resync_snapshot = True
            return False
        if wal_size < int(saved.get("shipped_offset", 0)):
            self.needs_resync_snapshot = True
            return False
        return True

    def unshipped_bytes(self) -> int:
        try:
            wal_size = self.wal_path.stat().st_size
        except FileNotFoundError:
            return 0
        with self.wal_rotate_lock:
            return max(0, wal_size - self.shipped_offset)

    def ship_once(self, max_bytes: int = SHIP_CATCHUP_MAX_BYTES) -> str:
        """Ship one contiguous batch of checksum-verified WAL frames; returns ``shipped|idle|quota|io``."""
        with self._ship_lock:
            if self._closed_for_shipping:
                return "idle"
            if self.needs_resync_snapshot or self.base_snapshot is None:
                return "idle"
            if self.manifest_pending:
                try:
                    self.write_manifest(clean_shutdown=False)
                except OSError as exc:
                    return "quota" if exc.errno in lease.FULL_ERRNOS else "io"

            with self.wal_rotate_lock:
                try:
                    with open(self.wal_path, "rb") as handle:
                        wal_size = os.fstat(handle.fileno()).st_size
                        if wal_size < WAL_HEADER_SIZE:
                            return "idle"
                        hdr_bytes = handle.read(WAL_HEADER_SIZE)
                        try:
                            header = parse_wal_header(hdr_bytes)
                        except ValueError as exc:
                            self.log(f"invalid local wal header: {exc}")
                            return "idle"

                        cycle = self.wal_cycle
                        if self.awaiting_wal_header:
                            start_offset = WAL_HEADER_SIZE
                            prev_c0, prev_c1 = header.cksum1, header.cksum2
                            include_header = True
                            first_frame = 1
                            next_seg_seq = 1
                        else:
                            if self.wal_header is None or (header.salt1, header.salt2) != (
                                self.wal_header.salt1,
                                self.wal_header.salt2,
                            ):
                                self.needs_resync_snapshot = True
                                return "idle"
                            start_offset = self.shipped_offset
                            prev_c0, prev_c1 = self.last_cksum
                            include_header = False
                            first_frame = self.frame_count + 1
                            next_seg_seq = self.seg_seq + 1

                        if start_offset >= wal_size:
                            return "idle"
                        frame_size = WAL_FRAME_HEADER_SIZE + header.page_size
                        handle.seek(start_offset)
                        window = handle.read(max(max_bytes, frame_size))
                except FileNotFoundError:
                    return "idle"
                except OSError as exc:
                    self.log(f"read local wal failed: {exc}")
                    return "io"

                scan = scan_valid_wal_frames(window, header, 0, prev_c0, prev_c1, max_bytes=max_bytes)
                if scan.frame_count <= 0 or scan.end_offset <= 0:
                    return "idle"

                chunk = (hdr_bytes + window[: scan.end_offset]) if include_header else window[: scan.end_offset]
                new_shipped_offset = start_offset + scan.end_offset
                last_frame = first_frame + scan.frame_count - 1
                epoch = self.epoch

            # Compress and upload outside wal_rotate_lock so DB writes never stall on NFS.
            compressed = gzip.compress(chunk, compresslevel=GZIP_LEVEL)
            gz_sha = hashlib.sha256(compressed).hexdigest()
            raw_sha = hashlib.sha256(chunk).hexdigest()
            seg_name = f"wal-c{cycle:06d}-seg-{next_seg_seq:08d}-f{first_frame:08d}-{last_frame:08d}.wal.gz"
            wal_dir = lease.epoch_dir(self.epochs_dir, epoch) / "wal"
            seg_path = wal_dir / seg_name
            rel_path = f"ep-{epoch:08d}/wal/{seg_name}"
            seg_meta = {
                "path": rel_path,
                "sha256": gz_sha,
                "raw_sha256": raw_sha,
                "cycle": cycle,
                "seg_seq": next_seg_seq,
                "first_frame": first_frame,
                "last_frame": last_frame,
                "has_header": include_header,
                "page_size": header.page_size,
                "salt1": header.salt1,
                "salt2": header.salt2,
                "end_cksum1": scan.end_cksum1,
                "end_cksum2": scan.end_cksum2,
                "bytes": len(compressed),
                "raw_bytes": len(chunk),
            }

            try:
                place.ensure_dir_synced(wal_dir)
                place.save_atomic_bytes(seg_path, compressed)
                with self._manifest_lock:
                    if self.epoch != epoch or self._closed_for_shipping:
                        return "idle"
                    self.wal_segments.append(seg_meta)
                    doc = self._build_manifest_locked(clean_shutdown=False)
                    place.save(lease.epoch_dir(self.epochs_dir, epoch) / "manifest.json", doc)
            except OSError as exc:
                with self._manifest_lock:
                    if self.wal_segments and self.wal_segments[-1].get("path") == rel_path:
                        self.wal_segments.pop()
                if exc.errno in lease.FULL_ERRNOS:
                    return "quota"
                return "io"

            with self.wal_rotate_lock:
                if self.wal_cycle == cycle and self.epoch == epoch:
                    self.wal_header = header
                    self.awaiting_wal_header = False
                    self.shipped_offset = new_shipped_offset
                    self.frame_count = last_frame
                    self.seg_seq = next_seg_seq
                    self.last_cksum = (scan.end_cksum1, scan.end_cksum2)
                    self._save_ship_state_locked()
            return "shipped"

    def try_truncate_wal(
        self,
        conn: sqlite3.Connection,
        idle_s: float,
        force: bool = False,
        pin_for_snapshot: bool = False,
    ) -> tuple[bool, int]:
        """Cycle-boundary ``PRAGMA wal_checkpoint(TRUNCATE)`` guarded by ``wal_rotate_lock`` and double-checked inside."""
        with self.wal_rotate_lock:
            if self.snapshot_pin:
                return False, self.wal_cycle
            try:
                wal_end = self.wal_path.stat().st_size
            except FileNotFoundError:
                wal_end = 0
            # Re-verify under lock: never truncate if unshipped frames remain, except when folding all frames into a baseline resync snapshot.
            allow_resync_fold = force and pin_for_snapshot and (self.needs_resync_snapshot or self.base_snapshot is None)
            if wal_end > 0 and self.shipped_offset < wal_end and not allow_resync_fold:
                return False, self.wal_cycle
            if not force:
                if decide_checkpoint(self.shipped_offset, wal_end, wal_end, idle_s, self.snapshot_pin) != "truncate":
                    return False, self.wal_cycle

            cursor = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            row = cursor.fetchone()
            cursor.close()
            if row is None or row[0] != 0 or (row[1] >= 0 and row[1] != row[2]):
                return False, self.wal_cycle

            if wal_end > 0 or not self.awaiting_wal_header:
                self.wal_cycle += 1
                self.awaiting_wal_header = True
                self.shipped_offset = 0
                self.frame_count = 0
                self.seg_seq = 0
                self.wal_header = None
                self.last_cksum = (0, 0)
            if pin_for_snapshot:
                self.snapshot_pin = True
            self._save_ship_state_locked()
            return True, self.wal_cycle

    def release_snapshot_pin(self) -> None:
        with self.wal_rotate_lock:
            self.snapshot_pin = False

    def take_snapshot(self, pin_db_fn, base_seq: int = 0, clear_cancel: bool = False) -> dict | None:
        """Freeze main DB for <1s local copy (``snapshot_pin`` in ``try/finally``), then verify, gzip and upload unpinned."""
        with self._snap_lock:
            if self.snapshot_in_flight:
                return None
            if not clear_cancel and self.cancel_snapshot.is_set():
                return None
            self.snapshot_in_flight = True
            if clear_cancel:
                self.cancel_snapshot.clear()

        snap_tmp = self.local_dir / "snap.tmp.sqlite"
        snap_gz_tmp = self.local_dir / "snap.tmp.sqlite.gz"
        try:
            # Flush remaining frames first so cycle-boundary TRUNCATE starts clean.
            while not self.cancel_snapshot.is_set():
                outcome = self.ship_once()
                if outcome == "idle":
                    break
                if outcome != "shipped":
                    return None
            if self.cancel_snapshot.is_set():
                return None

            ok, snap_base_cycle = pin_db_fn()
            if not ok:
                return None

            # Short pin window: only the local static byte copy holds snapshot_pin.
            try:
                raw_hash = hashlib.sha256()
                with open(self.local_db_path, "rb") as src, open(snap_tmp, "wb") as dst:
                    while True:
                        if self.cancel_snapshot.is_set():
                            return None
                        chunk = src.read(SNAP_CHUNK_BYTES)
                        if not chunk:
                            break
                        dst.write(chunk)
                        raw_hash.update(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
            finally:
                self.release_snapshot_pin()

            if self.cancel_snapshot.is_set():
                return None
            if not verify_sqlite_integrity(snap_tmp, immutable=True):
                raise RuntimeError("snapshot integrity_check failed")
            raw_sha = raw_hash.hexdigest()

            # Unpinned phase: stream-compress in 1 MiB chunks checking cancel_snapshot every chunk.
            with open(snap_tmp, "rb") as src, open(snap_gz_tmp, "wb") as raw_out:
                with gzip.GzipFile(filename="", mode="wb", compresslevel=GZIP_LEVEL, fileobj=raw_out, mtime=0) as gz:
                    while True:
                        if self.cancel_snapshot.is_set():
                            return None
                        chunk = src.read(SNAP_CHUNK_BYTES)
                        if not chunk:
                            break
                        gz.write(chunk)
                raw_out.flush()
                os.fsync(raw_out.fileno())

            if self.cancel_snapshot.is_set():
                return None

            gz_sha = sha256_file(snap_gz_tmp)
            gz_bytes = snap_gz_tmp.stat().st_size
            with self._manifest_lock:
                self.snap_seq += 1
                snap_seq = self.snap_seq
                epoch = self.epoch

            snap_name = f"snap-{snap_seq:08d}-c{snap_base_cycle:06d}-seq{base_seq}.sqlite.gz"
            snaps_dir = lease.epoch_dir(self.epochs_dir, epoch) / "snapshots"
            place.ensure_dir_synced(snaps_dir)
            dest_gz = snaps_dir / snap_name
            dest_sha = snaps_dir / f"{snap_name}.sha256"

            # Atomic stream-upload into epoch snapshots directory.
            tmp_upload = snaps_dir / f".{snap_name}.{os.getpid()}.tmp"
            try:
                with open(snap_gz_tmp, "rb") as src, open(tmp_upload, "wb") as dst:
                    while True:
                        if self.cancel_snapshot.is_set():
                            return None
                        chunk = src.read(SNAP_CHUNK_BYTES)
                        if not chunk:
                            break
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.chmod(tmp_upload, 0o600)
                os.replace(tmp_upload, dest_gz)
                place.fsync_dir(snaps_dir)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_upload)

            place.save_atomic_bytes(dest_sha, f"{gz_sha}  {snap_name}\n".encode("ascii"))
            snap_info = {
                "path": f"ep-{epoch:08d}/snapshots/{snap_name}",
                "sha256": gz_sha,
                "raw_sha256": raw_sha,
                "snap_seq": snap_seq,
                "base_cycle": snap_base_cycle,
                "base_seq": base_seq,
                "bytes": gz_bytes,
                "source_epoch": epoch,
            }

            with self._manifest_lock:
                if self.epoch != epoch or self._closed_for_shipping or self.cancel_snapshot.is_set():
                    return None
                self.base_snapshot = snap_info
                self.inherited_wal_segments = []
                self.wal_segments = [seg for seg in self.wal_segments if int(seg.get("cycle", 0)) >= snap_base_cycle]
                self.own_snapshot_published = True
                self.pending_generation_publish = False
                self.needs_resync_snapshot = False
                doc = self._build_manifest_locked(clean_shutdown=False)
                place.save(lease.epoch_dir(self.epochs_dir, epoch) / "manifest.json", doc)

            self.gc_epoch_dir()
            return snap_info
        finally:
            for artifact in (snap_tmp, Path(f"{snap_tmp}-wal"), Path(f"{snap_tmp}-shm"), snap_gz_tmp):
                with contextlib.suppress(OSError):
                    os.unlink(artifact)
            with self._snap_lock:
                self.snapshot_in_flight = False

    def gc_epoch_dir(self) -> None:
        """Delete obsolete WAL segments and old snapshots ONLY within own epoch after self-snapshot is published.

        Never touches any ``ep-*.claim`` files anywhere.
        """
        with self._manifest_lock:
            if not self.own_snapshot_published or self.inherited_wal_segments or not self.base_snapshot:
                return
            epoch = self.epoch
            base_cycle = int(self.base_snapshot.get("base_cycle", 0))
            live_wal = {seg["path"] for seg in self.wal_segments if isinstance(seg.get("path"), str)}
            live_snap = str(self.base_snapshot.get("path") or "")

        ep_dir = lease.epoch_dir(self.epochs_dir, epoch)
        wal_dir = ep_dir / "wal"
        if wal_dir.is_dir():
            for path in list(wal_dir.glob("wal-c*.wal.gz")):
                rel = f"ep-{epoch:08d}/wal/{path.name}"
                if rel in live_wal:
                    continue
                try:
                    cycle_str = path.name.split("-")[1][1:]
                    seg_cycle = int(cycle_str)
                except (IndexError, ValueError):
                    continue
                if seg_cycle < base_cycle:
                    with contextlib.suppress(OSError):
                        path.unlink()

        snaps_dir = ep_dir / "snapshots"
        if snaps_dir.is_dir():
            snaps = sorted(snaps_dir.glob("snap-*.sqlite.gz"), key=lambda p: p.name, reverse=True)
            for stale in snaps[SNAPSHOT_KEEP:]:
                rel = f"ep-{epoch:08d}/snapshots/{stale.name}"
                if rel == live_snap:
                    continue
                with contextlib.suppress(OSError):
                    stale.unlink()
                with contextlib.suppress(OSError):
                    (snaps_dir / f"{stale.name}.sha256").unlink()

    def reset_for_staged_load(self, swap_fn) -> None:
        """Atomically swap the local database under full shipper locks, clearing stale replica lineage until resync."""
        with self._ship_lock, self._manifest_lock, self.wal_rotate_lock:
            new_generation = swap_fn()
            self.wal_cycle += 1
            self.awaiting_wal_header = True
            self.shipped_offset = 0
            self.frame_count = 0
            self.seg_seq = 0
            self.wal_header = None
            self.last_cksum = (0, 0)
            self.generation = new_generation
            self.base_snapshot = None
            self.inherited_wal_segments = []
            self.wal_segments = []
            self.own_snapshot_published = False
            self.pending_generation_publish = False
            self.needs_resync_snapshot = True
            self.manifest_pending = False

    def flush_sync(self, budget: float = FLUSH_BUDGET, close_shipping: bool = False) -> bool:
        """Preempt any in-flight snapshot immediately and flush remaining WAL segments within ``budget`` seconds."""
        self.cancel_snapshot.set()
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            outcome = self.ship_once()
            if outcome == "idle":
                with self._ship_lock:
                    if self._closed_for_shipping:
                        return False
                    if self.needs_resync_snapshot or self.base_snapshot is None:
                        if close_shipping:
                            self._closed_for_shipping = True
                        return False
                    try:
                        self.write_manifest(clean_shutdown=True)
                    except OSError as exc:
                        self.log(f"clean_shutdown manifest write failed: {exc}")
                        if close_shipping:
                            self._closed_for_shipping = True
                        return False
                    if close_shipping:
                        self._closed_for_shipping = True
                    return True
            if outcome != "shipped":
                if close_shipping:
                    with self._ship_lock:
                        self._closed_for_shipping = True
                return False
        if close_shipping:
            with self._ship_lock:
                self._closed_for_shipping = True
        return False

    def retarget_epoch(self, new_epoch: int, generation: str) -> bool:
        """Switch shipper to ``new_epoch`` (after reclaiming ``ep-<E+1>.claim`` from ``degraded_ro``) with manifest inheritance.

        Returns ``True`` only once a valid ``ep-<new_epoch>/manifest.json`` (non-null ``base_snapshot``) has been durably written.
        """
        with self._ship_lock:
            with self._manifest_lock, self.wal_rotate_lock:
                self.inherited_wal_segments = list(self.inherited_wal_segments) + list(self.wal_segments)
                self.wal_segments = []
                self.epoch = new_epoch
                self.generation = generation
                self.own_snapshot_published = False
                self.snap_seq = 0
                has_base = self.base_snapshot is not None
                self.manifest_pending = has_base
                if not has_base:
                    self.needs_resync_snapshot = True
                self._save_ship_state_locked()
            if not has_base:
                return False
            try:
                self.write_manifest(clean_shutdown=False)
                return True
            except OSError as exc:
                self.log(f"inherited manifest write for ep-{new_epoch:08d} deferred: {exc}")
                return False
