"""Immutable epoch claims, preallocated dual-slot heartbeats and split-brain fencing without network flock."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import threading
import time
import uuid
import zlib

from covey.state import place

HB_INTERVAL = 10.0
ISOLATION_RO_SECONDS = 45.0
LEASE_TTL = 60.0
OBSERVE_POLL = 5.0
HB_SLOT_SIZE = 4096
HB_HEADER = struct.Struct(">II")  # (crc32, payload_bytes)
CLAIM_RE = re.compile(r"^ep-(\d{8})\.claim$")
HARDLINK_FALLBACK_ERRNOS = frozenset({errno.EPERM, errno.ENOSYS, errno.EOPNOTSUPP, errno.EXDEV})
FULL_ERRNOS = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})
WRITABLE_LEASE_STATES = frozenset({"healthy", "degraded_quota", "degraded_io", "catching_up"})


@dataclass(frozen=True)
class OwnerIdentity:
    """Process identity tuple used to recognize same-container restarts safely across shared-UTS hosts."""

    boot_id: str
    pid_ns: str
    net_ns: str
    pid: int
    proc_start: int
    host: str
    service_id: str


@dataclass(frozen=True)
class ClaimInfo:
    """Parsed contents of an immutable ``ep-<E>.claim`` file (invalid claims are never deleted)."""

    epoch: int
    path: Path | None
    valid: bool
    boot_id: str = ""
    pid_ns: str = ""
    net_ns: str = ""
    pid: int = 0
    proc_start: int = 0
    service_id: str = ""
    holder_alive: bool | None = None


@dataclass(frozen=True)
class HeartbeatState:
    """Merged view of an epoch's dual heartbeat slots (``hb_seq=None`` when neither slot exists)."""

    hb_seq: int | None
    state: str
    epoch: int
    slot: int | None = None
    read_error: bool = False


def proc_start_ticks(pid: int) -> int | None:
    """Field 22 (``starttime``) of ``/proc/<pid>/stat`` on Linux, or ``None`` if the process is gone."""
    if not sys.platform.startswith("linux") or pid <= 0:
        return None
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    _, sep, tail = raw.rpartition(")")
    if not sep:
        return None
    fields = tail.split()
    if len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def current_identity(service_id: str | None = None) -> OwnerIdentity:
    """Collect this process's ``(boot_id, pid_ns, net_ns, pid, proc_start)`` identity."""
    pid = os.getpid()
    boot_id = ""
    pid_ns = ""
    net_ns = ""
    if sys.platform.startswith("linux"):
        with contextlib.suppress(OSError):
            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        with contextlib.suppress(OSError):
            pid_ns = os.readlink("/proc/self/ns/pid")
        with contextlib.suppress(OSError):
            net_ns = os.readlink("/proc/self/ns/net")
    return OwnerIdentity(
        boot_id=boot_id,
        pid_ns=pid_ns,
        net_ns=net_ns,
        pid=pid,
        proc_start=proc_start_ticks(pid) or 0,
        host=socket.gethostname(),
        service_id=service_id or uuid.uuid4().hex,
    )


def _field(obj, name: str, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def same_container(claim, self_id) -> bool:
    """Whether ``claim`` and ``self_id`` share identical non-empty ``(boot_id, pid_ns, net_ns)``."""
    if not _field(claim, "valid", False):
        return False
    c_boot = str(_field(claim, "boot_id", "") or "")
    c_pid_ns = str(_field(claim, "pid_ns", "") or "")
    c_net_ns = str(_field(claim, "net_ns", "") or "")
    if not (c_boot and c_pid_ns and c_net_ns):
        return False
    return (
        c_boot == str(_field(self_id, "boot_id", "") or "")
        and c_pid_ns == str(_field(self_id, "pid_ns", "") or "")
        and c_net_ns == str(_field(self_id, "net_ns", "") or "")
    )


def same_container_process_alive(claim: ClaimInfo) -> bool:
    """Verify whether the PID recorded in a same-container claim is still the exact same live process."""
    actual = proc_start_ticks(claim.pid)
    if actual is None:
        return False
    if claim.proc_start > 0 and actual != claim.proc_start:
        return False
    return True


def decide_takeover(highest_claim, hb_state, self_id, observed_mono: float, ttl: float = LEASE_TTL) -> str:
    """Pure decision function for epoch takeover eligibility (shared with formal verification).

    Returns:
    - ``"takeover"``: safe to atomically claim the next epoch now.
    - ``"self"``: ``highest_claim`` already belongs to ``self_id``.
    - ``"reset"``: heartbeat read encountered an error; caller must reset its monotonic observation timer.
    - ``"observe"``: continue observing until ``observed_mono >= ttl`` with stationary heartbeat sequence.
    """
    if highest_claim is None:
        return "takeover"
    if same_container(highest_claim, self_id):
        claim_sid = str(_field(highest_claim, "service_id", "") or "")
        self_sid = str(_field(self_id, "service_id", "") or "")
        if claim_sid and self_sid and claim_sid == self_sid:
            return "self"
        if _field(highest_claim, "holder_alive", None) is False:
            return "takeover"
    if hb_state is not None and bool(_field(hb_state, "read_error", False)):
        return "reset"
    if observed_mono >= ttl:
        return "takeover"
    return "observe"


def write_gate(
    now_mono: float,
    last_hb_start_mono: float,
    isolation_ro_s: float = ISOLATION_RO_SECONDS,
    lease_state: str = "healthy",
) -> str:
    """Pure in-memory write-transaction gate executed on the database thread before every write.

    Returns:
    - ``"allow"``: lease is writable and renewed strictly within ``isolation_ro_s``.
    - ``"enter_ro"``: renewal window expired (``>= isolation_ro_s``); caller must transition to ``degraded_ro``.
    - ``"reject_degraded_ro"``: already in read-only isolation; must reclaim ``ep-<E+1>.claim`` first.
    - ``"reject_unclaimed_ro"``: started in read-only mode without holding any epoch claim.
    - ``"fenced"``: superseded by a newer epoch claim.
    - ``"reject_not_ready"``: still observing, recovering or draining.
    """
    if lease_state == "fenced":
        return "fenced"
    if lease_state == "unclaimed_ro":
        return "reject_unclaimed_ro"
    if lease_state == "degraded_ro":
        return "reject_degraded_ro"
    if lease_state not in WRITABLE_LEASE_STATES:
        return "reject_not_ready"
    if last_hb_start_mono <= 0.0 or (now_mono - last_hb_start_mono) >= isolation_ro_s:
        return "enter_ro"
    return "allow"


def encode_hb_frame(payload: dict) -> bytes:
    """Encode ``payload`` into a fixed 4096-byte slot: ``crc32(4B) | len(4B) | utf8-json | zero-pad``."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    max_body = HB_SLOT_SIZE - HB_HEADER.size
    if len(body) > max_body:
        raise ValueError(f"heartbeat payload {len(body)} bytes exceeds {max_body}")
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return HB_HEADER.pack(crc, len(body)) + body + b"\x00" * (max_body - len(body))


def decode_hb_frame(raw: bytes) -> dict | None:
    """Decode one 4096-byte heartbeat slot; ``None`` for a freshly preallocated all-zero slot, ValueError if corrupt."""
    if len(raw) != HB_SLOT_SIZE:
        raise ValueError(f"heartbeat slot size {len(raw)} != {HB_SLOT_SIZE}")
    crc, length = HB_HEADER.unpack_from(raw, 0)
    if crc == 0 and length == 0 and raw == b"\x00" * HB_SLOT_SIZE:
        return None
    max_body = HB_SLOT_SIZE - HB_HEADER.size
    if length == 0 or length > max_body:
        raise ValueError(f"heartbeat payload length out of range: {length}")
    body = raw[HB_HEADER.size : HB_HEADER.size + length]
    if (zlib.crc32(body) & 0xFFFFFFFF) != crc:
        raise ValueError("heartbeat crc32 mismatch")
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("heartbeat payload is not a JSON object")
    seq = doc.get("hb_seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise ValueError("heartbeat missing integer hb_seq")
    return doc


def claim_path(epochs_dir: Path, epoch: int) -> Path:
    return epochs_dir / f"ep-{epoch:08d}.claim"


def hb_slot_paths(epochs_dir: Path, epoch: int) -> tuple[Path, Path]:
    return epochs_dir / f"ep-{epoch:08d}.hb.0", epochs_dir / f"ep-{epoch:08d}.hb.1"


def epoch_dir(epochs_dir: Path, epoch: int) -> Path:
    return epochs_dir / f"ep-{epoch:08d}"


def list_claims(epochs_dir: Path) -> list[tuple[int, Path]]:
    """Return ``[(epoch, path), ...]`` for all ``ep-*.claim`` files sorted descending by epoch."""
    try:
        entries = list(os.scandir(epochs_dir))
    except FileNotFoundError:
        return []
    found: list[tuple[int, Path]] = []
    for entry in entries:
        match = CLAIM_RE.match(entry.name)
        if match:
            found.append((int(match.group(1)), Path(entry.path)))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def read_claim(path: Path, epoch: int) -> ClaimInfo:
    """Parse ``ep-<E>.claim`` without ever modifying or deleting malformed/0-byte claim files."""
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ClaimInfo(epoch=epoch, path=path, valid=False)
    if not raw.strip():
        return ClaimInfo(epoch=epoch, path=path, valid=False)
    try:
        doc = json.loads(raw)
    except ValueError:
        return ClaimInfo(epoch=epoch, path=path, valid=False)
    if not isinstance(doc, dict):
        return ClaimInfo(epoch=epoch, path=path, valid=False)
    pid = doc.get("pid")
    service_id = doc.get("service_id")
    doc_epoch = doc.get("epoch")
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or not isinstance(service_id, str)
        or not service_id
        or doc_epoch != epoch
    ):
        return ClaimInfo(epoch=epoch, path=path, valid=False)
    proc_start = doc.get("proc_start", 0)
    return ClaimInfo(
        epoch=epoch,
        path=path,
        valid=True,
        boot_id=str(doc.get("boot_id") or ""),
        pid_ns=str(doc.get("pid_ns") or ""),
        net_ns=str(doc.get("net_ns") or ""),
        pid=pid,
        proc_start=proc_start if isinstance(proc_start, int) and not isinstance(proc_start, bool) else 0,
        service_id=service_id,
    )


def preallocate_hb_slots(epochs_dir: Path, epoch: int) -> tuple[int, int]:
    """Preallocate both fixed 4096-byte heartbeat slots atomically with real zero blocks and ``fsync`` (never sparse)."""
    slot0, slot1 = hb_slot_paths(epochs_dir, epoch)
    zeros = b"\x00" * HB_SLOT_SIZE
    fds: list[int] = []
    try:
        for slot_path in (slot0, slot1):
            tmp_slot = epochs_dir / f".{slot_path.name}.{uuid.uuid4().hex}.tmp"
            tmp_fd = os.open(tmp_slot, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            try:
                try:
                    written = 0
                    while written < HB_SLOT_SIZE:
                        written += os.pwrite(tmp_fd, zeros[written:], written)
                    os.fsync(tmp_fd)
                finally:
                    os.close(tmp_fd)
                os.replace(tmp_slot, slot_path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_slot)
                raise
            fds.append(os.open(slot_path, os.O_RDWR | os.O_CLOEXEC))
        place.fsync_dir(epochs_dir)
    except BaseException:
        for fd in fds:
            with contextlib.suppress(OSError):
                os.close(fd)
        raise
    return fds[0], fds[1]


def write_hb_slot(fds: tuple[int, int], hb_seq: int, payload: dict) -> tuple[float, int]:
    """In-place ``os.pwrite + os.fsync`` to slot ``hb_seq % 2``, returning ``(t_start_mono, slot_idx)``."""
    slot = hb_seq % 2
    frame = encode_hb_frame({**payload, "hb_seq": hb_seq})
    fd = fds[slot]
    t_start = time.monotonic()
    written = 0
    while written < HB_SLOT_SIZE:
        written += os.pwrite(fd, frame[written:], written)
    os.fsync(fd)
    return t_start, slot


def read_heartbeat(epochs_dir: Path, epoch: int) -> HeartbeatState:
    """Read both dual heartbeat slots for ``epoch`` and return the highest valid ``hb_seq`` (or ``None`` sentinel).

    Storage I/O errors always report ``read_error=True`` so callers reset observation timers. A single torn/corrupt
    slot when the sibling slot decodes cleanly uses the intact slot rather than livelocking takeover.
    """
    slot0, slot1 = hb_slot_paths(epochs_dir, epoch)
    best: tuple[int, int, dict] | None = None
    saw_io_error = False
    saw_decode_error = False
    for idx, path in enumerate((slot0, slot1)):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            saw_io_error = True
            continue
        try:
            doc = decode_hb_frame(raw)
        except ValueError:
            saw_decode_error = True
            continue
        if doc is None:
            continue
        seq = doc["hb_seq"]
        if best is None or seq > best[0]:
            best = (seq, idx, doc)
    if saw_io_error:
        return HeartbeatState(
            hb_seq=best[0] if best is not None else None,
            state=str(best[2].get("state") or "") if best is not None else "",
            epoch=epoch,
            slot=best[1] if best is not None else None,
            read_error=True,
        )
    if best is not None:
        return HeartbeatState(
            hb_seq=best[0],
            state=str(best[2].get("state") or ""),
            epoch=epoch,
            slot=best[1],
            read_error=False,
        )
    if saw_decode_error:
        return HeartbeatState(hb_seq=None, state="", epoch=epoch, slot=None, read_error=True)
    return HeartbeatState(hb_seq=None, state="", epoch=epoch, slot=None, read_error=False)


def try_acquire_claim(epochs_dir: Path, epoch: int, identity: OwnerIdentity) -> bool:
    """Atomically create immutable ``ep-<E>.claim`` via ``os.link`` (with ``samestat`` retry check and ``O_EXCL`` fallback)."""
    if not epochs_dir.is_dir():
        place.ensure_dir_synced(epochs_dir.parent)
        epochs_dir.mkdir(mode=0o700, exist_ok=True)
        place.fsync_dir(epochs_dir.parent)
    target = claim_path(epochs_dir, epoch)
    body = json.dumps(
        {
            "epoch": epoch,
            "service_id": identity.service_id,
            "boot_id": identity.boot_id,
            "pid_ns": identity.pid_ns,
            "net_ns": identity.net_ns,
            "pid": identity.pid,
            "proc_start": identity.proc_start,
            "host": identity.host,
            "claimed_at": time.time(),
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8") + b"\n"

    tmp = epochs_dir / f".claim.{uuid.uuid4().hex}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        try:
            written = 0
            while written < len(body):
                written += os.write(fd, body[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, target)
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            place.fsync_dir(epochs_dir)
            return True
        except FileExistsError:
            same = False
            with contextlib.suppress(OSError):
                same = os.path.samestat(os.lstat(tmp), os.lstat(target))
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            if same:
                place.fsync_dir(epochs_dir)
                return True
            return False
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            if exc.errno not in HARDLINK_FALLBACK_ERRNOS:
                raise
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise

    # Filesystem does not support hard links: fall back to atomic O_CREAT | O_EXCL.
    try:
        excl_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        return False
    try:
        written = 0
        while written < len(body):
            written += os.write(excl_fd, body[written:])
        os.fsync(excl_fd)
    finally:
        os.close(excl_fd)
    place.fsync_dir(epochs_dir)
    return True


def has_newer_claim(epochs_dir: Path, epoch: int) -> bool:
    """Whether any claim file with epoch strictly greater than ``epoch`` exists."""
    if claim_path(epochs_dir, epoch + 1).exists():
        return True
    return any(ep > epoch for ep, _ in list_claims(epochs_dir))


class _HbSlotHandle:
    """Ref-counted wrapper over a dual-slot ``(fd0, fd1)`` pair so OS fds never close while ``beat_once`` holds them."""

    def __init__(self, fds: tuple[int, int]):
        self.fds = fds
        self._lock = threading.Lock()
        self._refs = 0
        self._retired = False
        self._closed = False

    def acquire(self) -> tuple[int, int] | None:
        with self._lock:
            if self._retired or self._closed:
                return None
            self._refs += 1
            return self.fds

    def release(self) -> None:
        to_close: tuple[int, int] | None = None
        with self._lock:
            self._refs -= 1
            if self._refs <= 0 and self._retired and not self._closed:
                self._closed = True
                to_close = self.fds
        if to_close is not None:
            for fd in to_close:
                with contextlib.suppress(OSError):
                    os.close(fd)

    def retire(self) -> None:
        to_close: tuple[int, int] | None = None
        with self._lock:
            self._retired = True
            if self._refs <= 0 and not self._closed:
                self._closed = True
                to_close = self.fds
        if to_close is not None:
            for fd in to_close:
                with contextlib.suppress(OSError):
                    os.close(fd)


class LeaseManager:
    """Owns immutable epoch claims, dual-slot heartbeat renewal and fencing state for one state directory."""

    def __init__(
        self,
        epochs_dir: Path,
        identity: OwnerIdentity,
        log,
        ttl: float | None = None,
        hb_interval: float | None = None,
        observe_poll: float | None = None,
        isolation_ro_s: float | None = None,
    ):
        self.epochs_dir = Path(epochs_dir)
        self.identity = identity
        self.log = log
        self.ttl = LEASE_TTL if ttl is None else ttl
        self.hb_interval = HB_INTERVAL if hb_interval is None else hb_interval
        self.observe_poll = OBSERVE_POLL if observe_poll is None else observe_poll
        self.isolation_ro_s = ISOLATION_RO_SECONDS if isolation_ro_s is None else isolation_ro_s
        self._lock = threading.Lock()
        self.epoch = 0
        self.lease_state = "observing"
        self._hb_handle: _HbSlotHandle | None = None
        self.hb_seq = 0
        self.last_hb_lease_start_mono = 0.0
        self.last_hb_error = ""
        self.fenced_event = threading.Event()
        self._fenced_wake = None
        self._stop_hb = threading.Event()
        self._hb_thread: threading.Thread | None = None
        # Persistent observation window state while retrying takeover from unclaimed_ro.
        self._ro_tracked_epoch = -1
        self._ro_last_hb_seq: int | None = None
        self._ro_obs_start = 0.0

    @property
    def hb_fds(self) -> tuple[int, int] | None:
        with self._lock:
            return self._hb_handle.fds if self._hb_handle is not None else None

    def set_fenced_wake(self, wake) -> None:
        """Register an immediate wakeup callback invoked once when the lease transitions to ``fenced``."""
        with self._lock:
            self._fenced_wake = wake

    def _detach_hb_handle_locked(self) -> _HbSlotHandle | None:
        handle = self._hb_handle
        self._hb_handle = None
        return handle

    def _activate_epoch(self, epoch: int, fds: tuple[int, int], state: str, hb_seq: int = 1) -> float:
        payload = {
            "epoch": epoch,
            "service_id": self.identity.service_id,
            "pid": self.identity.pid,
            "state": state,
        }
        t_start, _ = write_hb_slot(fds, hb_seq, payload)
        new_handle = _HbSlotHandle(fds)
        with self._lock:
            old_handle = self._detach_hb_handle_locked()
            self.epoch = epoch
            self._hb_handle = new_handle
            self.hb_seq = hb_seq
            self.last_hb_lease_start_mono = t_start
            self.last_hb_error = ""
            self.lease_state = state
        if old_handle is not None:
            old_handle.retire()
        return t_start

    def _arm_existing_epoch(self, epoch: int, last_seq: int, initial_state: str) -> str:
        """Attach to an epoch claim already owned by this exact process identity and arm its heartbeat slots."""
        slot0, slot1 = hb_slot_paths(self.epochs_dir, epoch)
        fds: tuple[int, int] | None = None
        try:
            if (
                slot0.is_file()
                and slot1.is_file()
                and slot0.stat().st_size == HB_SLOT_SIZE
                and slot1.stat().st_size == HB_SLOT_SIZE
            ):
                fd0 = os.open(slot0, os.O_RDWR | os.O_CLOEXEC)
                try:
                    fd1 = os.open(slot1, os.O_RDWR | os.O_CLOEXEC)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.close(fd0)
                    raise
                fds = (fd0, fd1)
            else:
                fds = preallocate_hb_slots(self.epochs_dir, epoch)
            self._activate_epoch(epoch, fds, initial_state, hb_seq=max(1, last_seq + 1))
        except OSError as exc:
            if fds is not None:
                for fd in fds:
                    with contextlib.suppress(OSError):
                        os.close(fd)
            if exc.errno in FULL_ERRNOS:
                self.log(f"re-arming self ep-{epoch:08d} hit full disk: {exc}")
                return "full"
            raise
        return "ok"

    def _claim_and_arm(self, target_epoch: int, initial_state: str) -> str:
        """Attempt atomic claim + dual-slot preallocation + first heartbeat; returns ``ok``, ``exists`` or ``full``."""
        try:
            acquired = try_acquire_claim(self.epochs_dir, target_epoch, self.identity)
        except OSError as exc:
            if exc.errno in FULL_ERRNOS:
                self.log(f"claim ep-{target_epoch:08d} hit full disk: {exc}")
                return "full"
            raise
        if not acquired:
            return "exists"
        try:
            fds = preallocate_hb_slots(self.epochs_dir, target_epoch)
        except OSError as exc:
            if exc.errno in FULL_ERRNOS:
                self.log(f"preallocate hb slots for ep-{target_epoch:08d} hit full disk: {exc}")
                return "full"
            raise
        try:
            self._activate_epoch(target_epoch, fds, initial_state, hb_seq=1)
        except OSError as exc:
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)
            if exc.errno in FULL_ERRNOS:
                self.log(f"first heartbeat for ep-{target_epoch:08d} hit full disk: {exc}")
                return "full"
            raise
        return "ok"

    def _observe_step(
        self,
        tracked_epoch: int,
        last_hb_seq: int | None,
        obs_start: float,
    ) -> tuple[str, int, int | None, float]:
        """Run one takeover observation step through ``decide_takeover`` (shared by boot and ``unclaimed_ro`` retries)."""
        claims = list_claims(self.epochs_dir)
        now = time.monotonic()
        if not claims:
            return "takeover", 0, None, now

        highest_epoch, highest_path = claims[0]
        hb = read_heartbeat(self.epochs_dir, highest_epoch)
        if highest_epoch != tracked_epoch:
            tracked_epoch = highest_epoch
            last_hb_seq = hb.hb_seq
            obs_start = now
        elif hb.read_error or hb.hb_seq != last_hb_seq:
            last_hb_seq = hb.hb_seq
            obs_start = now

        claim = read_claim(highest_path, highest_epoch)
        holder_alive: bool | None = None
        if claim.valid and same_container(claim, self.identity):
            holder_alive = same_container_process_alive(claim)
        probe_claim = ClaimInfo(
            epoch=claim.epoch,
            path=claim.path,
            valid=claim.valid,
            boot_id=claim.boot_id,
            pid_ns=claim.pid_ns,
            net_ns=claim.net_ns,
            pid=claim.pid,
            proc_start=claim.proc_start,
            service_id=claim.service_id,
            holder_alive=holder_alive,
        )
        observed = 0.0 if hb.read_error else (now - obs_start)
        decision = decide_takeover(probe_claim, hb, self.identity, observed, self.ttl)
        if decision == "reset":
            obs_start = now
        return decision, highest_epoch, last_hb_seq, obs_start

    def observe_and_claim(self, stop_event: threading.Event) -> tuple[bool, int]:
        """Observe current highest claim (same-container fast path or monotonic TTL) then atomically claim next epoch.

        Returns ``(True, new_epoch)`` once claimed and armed with a live heartbeat, or ``(False, highest_epoch)``
        if the disk is too full to allocate even ``.claim`` + 8 KiB ``.hb.{0,1}`` (entering ``unclaimed_ro``).
        """
        with self._lock:
            self.lease_state = "observing"

        tracked_epoch = -1
        last_hb_seq: int | None = None
        obs_start = time.monotonic()

        while not stop_event.is_set():
            decision, highest_epoch, last_hb_seq, obs_start = self._observe_step(
                tracked_epoch, last_hb_seq, obs_start
            )
            tracked_epoch = highest_epoch

            if decision == "self":
                if self.epoch != highest_epoch or self.hb_fds is None:
                    outcome = self._arm_existing_epoch(highest_epoch, last_hb_seq or 0, "recovering")
                    if outcome == "full":
                        with self._lock:
                            self.lease_state = "unclaimed_ro"
                            self._ro_tracked_epoch = tracked_epoch
                            self._ro_last_hb_seq = last_hb_seq
                            self._ro_obs_start = obs_start
                        return False, highest_epoch
                self.start_heartbeat()
                return True, highest_epoch

            if decision == "takeover":
                target_epoch = highest_epoch + 1
                outcome = self._claim_and_arm(target_epoch, "recovering")
                if outcome == "ok":
                    self.start_heartbeat()
                    return True, target_epoch
                if outcome == "full":
                    with self._lock:
                        self.lease_state = "unclaimed_ro"
                        self._ro_tracked_epoch = tracked_epoch
                        self._ro_last_hb_seq = last_hb_seq
                        self._ro_obs_start = obs_start
                    return False, highest_epoch
                # Another writer beat us to target_epoch; immediately loop to observe the new highest epoch.
                tracked_epoch = -1
                continue

            stop_event.wait(self.observe_poll)

        return False, max(tracked_epoch, 0)

    def start_heartbeat(self) -> None:
        with self._lock:
            if self._hb_thread is not None and self._hb_thread.is_alive():
                return
            self._stop_hb.clear()
            self._hb_thread = threading.Thread(target=self._hb_loop, name="state-heartbeat", daemon=True)
            self._hb_thread.start()

    def _hb_loop(self) -> None:
        while not self._stop_hb.wait(self.hb_interval):
            self.beat_once()

    def beat_once(self) -> bool:
        """Write one in-place dual-slot heartbeat; updates ``last_hb_lease_start_mono`` only after ``fsync`` succeeds."""
        with self._lock:
            state = self.lease_state
            epoch = self.epoch
            handle = self._hb_handle
            next_seq = self.hb_seq + 1
            if handle is None or epoch <= 0 or state in ("degraded_ro", "unclaimed_ro", "fenced", "observing"):
                return False
            fds = handle.acquire()
        if fds is None:
            return False

        try:
            try:
                if has_newer_claim(self.epochs_dir, epoch):
                    self._mark_fenced(f"newer claim detected past ep-{epoch:08d}", expected_epoch=epoch)
                    return False
                with self._lock:
                    if self.epoch != epoch or self.lease_state in ("degraded_ro", "unclaimed_ro", "fenced", "observing"):
                        return False
                    state = self.lease_state
                payload = {
                    "epoch": epoch,
                    "service_id": self.identity.service_id,
                    "pid": self.identity.pid,
                    "state": state,
                }
                t_start, _ = write_hb_slot(fds, next_seq, payload)
            except OSError as exc:
                now = time.monotonic()
                with self._lock:
                    if self.epoch == epoch:
                        self.last_hb_error = str(exc)
                        if (
                            self.last_hb_lease_start_mono > 0.0
                            and (now - self.last_hb_lease_start_mono) >= self.isolation_ro_s
                            and self.lease_state not in ("fenced", "unclaimed_ro")
                        ):
                            self.lease_state = "degraded_ro"
                        elif self.lease_state == "healthy":
                            self.lease_state = "degraded_io"
                self.log(f"heartbeat pwrite/fsync failed at ep-{epoch:08d}: {exc}")
                return False

            with self._lock:
                # Never silently pull out of degraded_ro/fenced without reclaiming ep-<E+1>.claim.
                if self.epoch != epoch or self.lease_state in ("degraded_ro", "unclaimed_ro", "fenced"):
                    return False
                self.hb_seq = next_seq
                self.last_hb_lease_start_mono = t_start
                self.last_hb_error = ""
            return True
        finally:
            handle.release()

    def _mark_fenced(self, reason: str, expected_epoch: int | None = None) -> bool:
        with self._lock:
            if expected_epoch is not None and self.epoch != expected_epoch:
                return False
            already = self.lease_state == "fenced"
            self.lease_state = "fenced"
            wake = self._fenced_wake
        self.fenced_event.set()
        if not already:
            self.log(f"fenced: {reason}")
            if wake is not None:
                wake()
        return True

    def check_write_gate(self, now_mono: float | None = None) -> str:
        """Pure in-memory write-gate check for the database thread (zero syscalls)."""
        now = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            decision = write_gate(now, self.last_hb_lease_start_mono, self.isolation_ro_s, self.lease_state)
            if decision == "enter_ro":
                self.lease_state = "degraded_ro"
        if decision == "enter_ro":
            self.log(f"entered degraded_ro: lease unrenewed for >= {self.isolation_ro_s:.1f}s")
        return decision

    def enter_read_only(self, reason: str) -> None:
        with self._lock:
            if self.lease_state in ("fenced", "unclaimed_ro"):
                return
            changed = self.lease_state != "degraded_ro"
            self.lease_state = "degraded_ro"
        if changed:
            self.log(f"entered degraded_ro: {reason}")

    def set_state(self, state: str) -> bool:
        """Update lease state while forbidding silent exit from ``fenced``, ``degraded_ro`` or ``unclaimed_ro`` to writable states."""
        with self._lock:
            if self.lease_state == "fenced":
                return False
            if self.lease_state in ("degraded_ro", "unclaimed_ro") and state in (WRITABLE_LEASE_STATES | {"recovering"}):
                return False
            self.lease_state = state
            return True

    def transition_if(
        self,
        allowed_from: frozenset[str] | tuple[str, ...],
        target: str,
        expected_epoch: int | None = None,
    ) -> bool:
        """Compare-and-swap state transition guarding background loops against stale local lease snapshots."""
        with self._lock:
            if self.lease_state == "fenced":
                return False
            if self.lease_state in ("degraded_ro", "unclaimed_ro") and target in (WRITABLE_LEASE_STATES | {"recovering"}):
                return False
            if expected_epoch is not None and self.epoch != expected_epoch:
                return False
            if self.lease_state not in allowed_from:
                return False
            self.lease_state = target
            return True

    def promote_writable(self, expected_epoch: int, target: str = "catching_up") -> bool:
        """Dedicated exit from ``recovering`` to a writable state after ``ep-<E>/manifest.json`` is persisted."""
        if target not in WRITABLE_LEASE_STATES:
            raise ValueError(f"promote_writable requires a writable state, got {target!r}")
        return self.transition_if(("recovering",), target, expected_epoch=expected_epoch)

    def try_reclaim_from_ro(self) -> str:
        """Exit ``degraded_ro`` or ``unclaimed_ro`` ONLY by atomically claiming a new epoch into non-writable ``recovering``."""
        with self._lock:
            state = self.lease_state
            current_epoch = self.epoch
            tracked_epoch = self._ro_tracked_epoch
            last_hb_seq = self._ro_last_hb_seq
            obs_start = self._ro_obs_start

        if state == "degraded_ro":
            target_epoch = current_epoch + 1
            try:
                outcome = self._claim_and_arm(target_epoch, "recovering")
            except OSError as exc:
                self.log(f"reclaim ep-{target_epoch:08d} failed: {exc}")
                return "retry"
            if outcome == "exists":
                self._mark_fenced(f"reclaim collision on ep-{target_epoch:08d}.claim", expected_epoch=current_epoch)
                return "fenced"
            if outcome == "ok":
                self.start_heartbeat()
                self.log(f"reclaimed lease at ep-{target_epoch:08d} from degraded_ro (awaiting manifest)")
                return "reclaimed"
            return "retry"

        if state == "unclaimed_ro":
            try:
                decision, highest_epoch, new_hb_seq, new_obs_start = self._observe_step(
                    tracked_epoch, last_hb_seq, obs_start
                )
            except OSError as exc:
                self.log(f"unclaimed_ro observe step failed: {exc}")
                return "retry"
            with self._lock:
                self._ro_tracked_epoch = highest_epoch
                self._ro_last_hb_seq = new_hb_seq
                self._ro_obs_start = new_obs_start

            if decision == "self":
                try:
                    outcome = self._arm_existing_epoch(highest_epoch, new_hb_seq or 0, "recovering")
                except OSError as exc:
                    self.log(f"unclaimed_ro re-arm ep-{highest_epoch:08d} failed: {exc}")
                    return "retry"
                if outcome == "ok":
                    self.start_heartbeat()
                    self.log(f"re-armed ep-{highest_epoch:08d} from unclaimed_ro")
                    return "claimed"
                return "retry"

            if decision != "takeover":
                return "retry"

            target_epoch = highest_epoch + 1
            try:
                outcome = self._claim_and_arm(target_epoch, "recovering")
            except OSError as exc:
                self.log(f"unclaimed_ro claim retry failed: {exc}")
                return "retry"
            if outcome == "ok":
                with self._lock:
                    self._ro_tracked_epoch = -1
                    self._ro_last_hb_seq = None
                    self._ro_obs_start = 0.0
                self.start_heartbeat()
                self.log(f"claimed ep-{target_epoch:08d} from unclaimed_ro")
                return "claimed"
            if outcome == "exists":
                with self._lock:
                    self._ro_tracked_epoch = -1
                    self._ro_last_hb_seq = None
                    self._ro_obs_start = 0.0
            return "retry"

        return "noop"

    def hb_age(self, now_mono: float | None = None) -> float | None:
        with self._lock:
            anchor = self.last_hb_lease_start_mono
        if anchor <= 0.0:
            return None
        now = time.monotonic() if now_mono is None else now_mono
        return round(max(0.0, now - anchor), 2)

    def close(self) -> None:
        self._stop_hb.set()
        thread = self._hb_thread
        if thread is not None and thread.is_alive():
            thread.join(2.0)
        with self._lock:
            handle = self._detach_hb_handle_locked()
        if handle is not None:
            handle.retire()
