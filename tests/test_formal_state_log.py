"""The tiered state engine's five pure decision functions held to formal/CoveyFormal/StateLog.lean.

Checks every exported case of ``tests/golden/formal/state_log.json`` directly against:
- ``covey.state.db.check_cursor``
- ``covey.state.lease.decide_takeover``
- ``covey.state.lease.write_gate``
- ``covey.state.wal_ship.decide_checkpoint``
- ``covey.state.recover.pick_authority``

When ``hypothesis`` is installed, also fuzzes randomized inputs and verifies the model's key invariants across
arbitrary timings, offsets, claim orderings and lease transitions.
"""
from __future__ import annotations

import json
import unittest

from support import REPO
from support.formal import out_of_sync

from covey.state import db, lease, recover, wal_ship

try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
except ImportError:  # hypothesis is a test dependency (CI installs it); without it randomized cases skip cleanly.
    given = None
    settings = None
    HealthCheck = None
    st = None

GOLDEN = REPO / "tests" / "golden" / "formal" / "state_log.json"
SYNC = out_of_sync("covey/state/{db,lease,wal_ship,recover}.py", "StateLog.lean")


def _build_claim_and_identity(probe: dict | None):
    self_id = lease.OwnerIdentity(
        boot_id="boot-1",
        pid_ns="pid:[100]",
        net_ns="net:[200]",
        pid=1234,
        proc_start=500,
        host="node-a",
        service_id="svc-self",
    )
    if probe is None:
        return None, self_id
    same_container = bool(probe["same_container"])
    same_service = bool(probe["same_service"])
    claim = lease.ClaimInfo(
        epoch=1,
        path=None,
        valid=True,
        boot_id=self_id.boot_id if same_container else "boot-other",
        pid_ns=self_id.pid_ns if same_container else "pid:[999]",
        net_ns=self_id.net_ns if same_container else "net:[999]",
        pid=1234 if same_service else 4321,
        proc_start=500 if same_service else 900,
        service_id=self_id.service_id if same_service else "svc-other",
        holder_alive=probe["holder_alive"],
    )
    return claim, self_id


def _valid_manifest(epoch: int) -> dict:
    return {
        "version": 2,
        "epoch": epoch,
        "generation": f"gen-{epoch}",
        "base_snapshot": {"path": f"ep-{epoch:08d}/snapshots/snap-00000001-c000001-seq0.sqlite.gz"},
        "inherited_wal_segments": [],
        "wal_segments": [],
    }


class StateLogDecisionTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = json.loads(GOLDEN.read_text(encoding="utf-8"))

    def test_check_cursor_matches_model(self) -> None:
        rows = self.cases["check_cursor"]
        self.assertGreaterEqual(len(rows), 80, SYNC)
        for req_gen, cur_gen, after_seq, min_seq, expected in rows:
            with self.subTest(req_gen=req_gen, cur_gen=cur_gen, after_seq=after_seq, min_seq=min_seq):
                got = db.check_cursor(f"gen-{req_gen}", f"gen-{cur_gen}", after_seq, min_seq)
                self.assertEqual(got, expected, SYNC)

    def test_decide_takeover_matches_model(self) -> None:
        rows = self.cases["decide_takeover"]
        self.assertGreaterEqual(len(rows), 100, SYNC)
        for probe, read_error, observed, ttl, expected in rows:
            claim, self_id = _build_claim_and_identity(probe)
            hb = lease.HeartbeatState(hb_seq=1, state="healthy", epoch=1, slot=1, read_error=read_error)
            with self.subTest(probe=probe, read_error=read_error, observed=observed, ttl=ttl):
                got = lease.decide_takeover(claim, hb, self_id, float(observed), float(ttl))
                self.assertEqual(got, expected, SYNC)

    def test_write_gate_matches_model(self) -> None:
        rows = self.cases["write_gate"]
        self.assertGreaterEqual(len(rows), 80, SYNC)
        for now_mono, last_hb_start, iso_s, state_name, expected in rows:
            with self.subTest(now=now_mono, last_hb=last_hb_start, iso=iso_s, state=state_name):
                got = lease.write_gate(float(now_mono), float(last_hb_start), float(iso_s), state_name)
                self.assertEqual(got, expected, SYNC)

    def test_decide_checkpoint_matches_model(self) -> None:
        rows = self.cases["decide_checkpoint"]
        self.assertGreaterEqual(len(rows), 200, SYNC)
        for shipped, wal_end, wal_bytes, idle_s, pin, expected in rows:
            with self.subTest(shipped=shipped, wal_end=wal_end, wal_bytes=wal_bytes, idle=idle_s, pin=pin):
                got = wal_ship.decide_checkpoint(shipped, wal_end, wal_bytes, float(idle_s), pin)
                self.assertEqual(got, expected, SYNC)

    def test_pick_authority_matches_model(self) -> None:
        rows = self.cases["pick_authority"]
        self.assertGreaterEqual(len(rows), 10, SYNC)
        for claims, valid_epochs, expected in rows:
            valid_set = set(valid_epochs)
            manifests = {ep: (_valid_manifest(ep) if ep in valid_set else {"epoch": ep, "valid": False})
                         for ep in set(claims) | valid_set}
            with self.subTest(claims=claims, valid_epochs=valid_epochs):
                picked_ep, picked_manifest = recover.pick_authority(claims, manifests)
                self.assertEqual(picked_ep, expected, SYNC)
                if expected is None:
                    self.assertIsNone(picked_manifest, SYNC)
                else:
                    self.assertEqual(picked_manifest, manifests[expected], SYNC)


class StateLogBoundaryTest(unittest.TestCase):
    def test_same_container_requires_all_three_namespaces_and_valid_claim(self) -> None:
        self_id = lease.OwnerIdentity("boot-1", "pid:[1]", "net:[1]", 10, 100, "h", "svc-1")
        malformed = lease.ClaimInfo(epoch=1, path=None, valid=False, boot_id="boot-1", pid_ns="pid:[1]",
                                    net_ns="net:[1]", pid=10, proc_start=100, service_id="svc-1", holder_alive=False)
        hb = lease.HeartbeatState(hb_seq=None, state="", epoch=1, slot=None, read_error=False)
        self.assertEqual(lease.decide_takeover(malformed, hb, self_id, 10.0, 60.0), "observe", SYNC)
        self.assertEqual(lease.decide_takeover(malformed, hb, self_id, 60.0, 60.0), "takeover", SYNC)

    def test_45s_write_gate_always_trips_before_60s_takeover(self) -> None:
        t_hb_start = 1000.0
        for state_name in lease.WRITABLE_LEASE_STATES:
            self.assertEqual(
                lease.write_gate(t_hb_start + lease.ISOLATION_RO_SECONDS, t_hb_start, lease.ISOLATION_RO_SECONDS, state_name),
                "enter_ro",
                SYNC,
            )
            self.assertEqual(
                lease.write_gate(t_hb_start + lease.LEASE_TTL, t_hb_start, lease.ISOLATION_RO_SECONDS, state_name),
                "enter_ro",
                SYNC,
            )

    def test_checkpoint_never_truncates_negative_or_unshipped_wal(self) -> None:
        self.assertEqual(wal_ship.decide_checkpoint(100, -1, wal_ship.TRUNCATE_BYTES, 120.0, False), "none", SYNC)
        self.assertEqual(wal_ship.decide_checkpoint(4096, 8192, wal_ship.TRUNCATE_BYTES, 120.0, False), "none", SYNC)
        self.assertEqual(wal_ship.decide_checkpoint(8192, 8192, wal_ship.TRUNCATE_BYTES, 120.0, True), "none", SYNC)
        self.assertEqual(wal_ship.decide_checkpoint(8192, 8192, wal_ship.TRUNCATE_BYTES, 0.0, False), "truncate", SYNC)


@unittest.skipIf(given is None, "hypothesis is not installed (pip install hypothesis)")
class StateLogPropertyTest(unittest.TestCase):
    def test_check_cursor_invariants(self) -> None:
        @settings(max_examples=120, deadline=None, database=None, derandomize=True,
                  suppress_health_check=list(HealthCheck))
        @given(
            req_gen=st.sampled_from(["g1", "g2", "g3"]),
            cur_gen=st.sampled_from(["g1", "g2", "g3"]),
            after_seq=st.integers(0, 500),
            min_seq=st.integers(0, 500),
        )
        def check(req_gen: str, cur_gen: str, after_seq: int, min_seq: int) -> None:
            verdict = db.check_cursor(req_gen, cur_gen, after_seq, min_seq)
            if req_gen != cur_gen:
                self.assertEqual(verdict, "generation_changed", SYNC)
            elif after_seq + 1 < min_seq:
                self.assertEqual(verdict, "cursor_expired", SYNC)
            else:
                self.assertEqual(verdict, "ok", SYNC)

        check()

    def test_write_gate_and_takeover_non_overlap(self) -> None:
        @settings(max_examples=120, deadline=None, database=None, derandomize=True,
                  suppress_health_check=list(HealthCheck))
        @given(
            last_hb=st.floats(min_value=1.0, max_value=10_000.0, allow_nan=False, allow_infinity=False),
            obs_delay=st.floats(min_value=0.0, max_value=500.0, allow_nan=False, allow_infinity=False),
            elapsed=st.floats(min_value=0.0, max_value=200.0, allow_nan=False, allow_infinity=False),
            state_name=st.sampled_from(sorted(lease.WRITABLE_LEASE_STATES)),
        )
        def check(last_hb: float, obs_delay: float, elapsed: float, state_name: str) -> None:
            now = last_hb + obs_delay + elapsed
            other_claim, self_id = _build_claim_and_identity(
                {"same_container": False, "same_service": False, "holder_alive": None}
            )
            hb = lease.HeartbeatState(hb_seq=5, state=state_name, epoch=1, slot=1, read_error=False)
            takeover = lease.decide_takeover(other_claim, hb, self_id, elapsed, lease.LEASE_TTL)
            gate = lease.write_gate(now, last_hb, lease.ISOLATION_RO_SECONDS, state_name)
            if takeover == "takeover":
                self.assertNotEqual(gate, "allow", SYNC)

        check()

    def test_decide_checkpoint_and_pick_authority_invariants(self) -> None:
        @settings(max_examples=120, deadline=None, database=None, derandomize=True,
                  suppress_health_check=list(HealthCheck))
        @given(
            shipped=st.integers(0, wal_ship.TRUNCATE_BYTES * 2),
            wal_end=st.integers(0, wal_ship.TRUNCATE_BYTES * 2),
            wal_bytes=st.integers(0, wal_ship.TRUNCATE_BYTES * 2),
            idle_s=st.floats(min_value=0.0, max_value=120.0, allow_nan=False, allow_infinity=False),
            pin=st.booleans(),
        )
        def check_ckpt(shipped: int, wal_end: int, wal_bytes: int, idle_s: float, pin: bool) -> None:
            verdict = wal_ship.decide_checkpoint(shipped, wal_end, wal_bytes, idle_s, pin)
            if verdict == "truncate":
                self.assertFalse(pin, SYNC)
                self.assertGreaterEqual(shipped, wal_end, SYNC)
                self.assertGreater(wal_bytes, 0, SYNC)
                self.assertTrue(wal_bytes >= wal_ship.TRUNCATE_BYTES or idle_s >= wal_ship.TRUNCATE_IDLE, SYNC)

        @settings(max_examples=120, deadline=None, database=None, derandomize=True,
                  suppress_health_check=list(HealthCheck))
        @given(
            claims=st.lists(st.integers(1, 20), max_size=12),
            valid=st.lists(st.integers(1, 20), max_size=12),
        )
        def check_auth(claims: list[int], valid: list[int]) -> None:
            valid_set = set(valid)
            manifests = {ep: (_valid_manifest(ep) if ep in valid_set else None) for ep in set(claims) | valid_set}
            picked, manifest = recover.pick_authority(claims, manifests)
            candidates = [ep for ep in claims if ep in valid_set]
            if not candidates:
                self.assertIsNone(picked, SYNC)
                self.assertIsNone(manifest, SYNC)
            else:
                self.assertEqual(picked, max(candidates), SYNC)
                self.assertEqual(manifest, manifests[max(candidates)], SYNC)

        check_ckpt()
        check_auth()


if __name__ == "__main__":
    unittest.main()
