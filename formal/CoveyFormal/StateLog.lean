import CoveyFormal.Explore

/-!
# Tiered state engine: change-stream cursors, chained WAL shipping, dual-slot epoch leases and idempotent CAS

Models the five pure decision functions and four invariant families of `covey/state/`:
* `covey/state/db.py` (`check_cursor`): monotonic change-stream cursor validation across generation changes and
  retention trims (`min_changes_seq`).
* `covey/state/wal_ship.py` (`decide_checkpoint`): cycle-boundary WAL truncation, short-window `snapshot_pin`,
  `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` and cross-epoch snapshot/WAL continuity.
* `covey/state/lease.py` (`decide_takeover`, `write_gate`): immutable `ep-<E>.claim`, preallocated fixed-size dual
  heartbeat slots `ep-<E>.hb.{0,1}`, 45s in-memory write gate vs 60s cross-host takeover observation window, and
  reclaiming `ep-<E+1>.claim` to pierce 30s NFS negative dentry caches when leaving `degraded_ro`.
* `covey/state/recover.py` (`pick_authority`): highest-epoch valid manifest selection over descending claims.
* `client_ops` idempotency ahead of optimistic-locking `expect_rev` checks.

`formal/Check.lean` verifies all proofs rest only on Lean's three standard axioms, confirms the safe transition
models find no counterexample within their bounds, and checks that all six known buggy variants still yield finite
counterexamples:
1. `bug_passive_checkpoint_while_degraded`
2. `bug_cas_before_idempotency`
3. `bug_shared_manifest_toctou`
4. `bug_implicit_ckpt_on_close_while_degraded`
5. `bug_mid_cycle_partial_replay`
6. `bug_degraded_quota_without_hb_or_ro`
-/

namespace CoveyFormal.StateLog

/-! ## 1. Monotonic change stream, generation publishing and cursor checks (`covey/state/db.py`) -/

inductive CursorVerdict where
  | ok
  | generationChanged
  | cursorExpired
deriving DecidableEq, Repr, Hashable, Inhabited

def CursorVerdict.name : CursorVerdict → String
  | .ok => "ok"
  | .generationChanged => "generation_changed"
  | .cursorExpired => "cursor_expired"

/-- Pure model of `covey.state.db.check_cursor(req_gen, cur_gen, after_seq, min_seq)`.
For non-negative `afterSeq` and `minSeq`, `afterSeq < minSeq - 1` is `afterSeq + 1 < minSeq` without Nat underflow. -/
def checkCursor (reqGen curGen afterSeq minSeq : Nat) : CursorVerdict :=
  if reqGen != curGen then .generationChanged
  else if afterSeq + 1 < minSeq then .cursorExpired
  else .ok

theorem cursor_generation_mismatch (reqGen curGen afterSeq minSeq : Nat) (h : reqGen ≠ curGen) :
    checkCursor reqGen curGen afterSeq minSeq = .generationChanged := by
  simp [checkCursor, h]

theorem cursor_expired_guards_trim (g afterSeq minSeq : Nat) (h : afterSeq + 1 < minSeq) :
    checkCursor g g afterSeq minSeq = .cursorExpired := by
  simp [checkCursor, h]

theorem cursor_ok_bounds (reqGen curGen afterSeq minSeq : Nat)
    (h : checkCursor reqGen curGen afterSeq minSeq = .ok) :
    reqGen = curGen ∧ minSeq ≤ afterSeq + 1 := by
  unfold checkCursor at h
  by_cases hgen : reqGen = curGen
  · subst hgen
    simp only [bne_self_eq_false, Bool.false_eq_true, ↓reduceIte] at h
    by_cases hlt : afterSeq + 1 < minSeq
    · simp [hlt] at h
    · exact ⟨rfl, Nat.le_of_not_lt hlt⟩
  · have hb : (reqGen != curGen) = true := by simp [hgen]
    simp [hb] at h

/-- Abstract change-log state tracking generation, monotonic seq, retained entries and trim floor. -/
structure StreamSt where
  generation : Nat := 1
  seq : Nat := 0
  entries : List Nat := []
  pendingGenerationPublish : Bool := false
  minChangesSeq : Nat := 1
deriving DecidableEq, Repr, Hashable

/-- Appending a change increments `seq` strictly and records the new sequence number. -/
def appendChange (s : StreamSt) : StreamSt :=
  let next := s.seq + 1
  { s with seq := next, entries := s.entries ++ [next] }

/-- Cold recovery after truncation or an unclean stop mints a strictly newer generation and marks it pending publish. -/
def recoverStream (s : StreamSt) (cleanShutdown truncated : Bool) : StreamSt :=
  if !cleanShutdown || truncated then
    { s with generation := s.generation + 1, pendingGenerationPublish := true }
  else
    s

/-- Trimming retained change rows advances `minChangesSeq` monotonically. -/
def trimChanges (s : StreamSt) (newMin : Nat) : StreamSt :=
  if newMin > s.minChangesSeq then
    { s with
      minChangesSeq := newMin,
      entries := s.entries.filter (fun x => x ≥ newMin) }
  else
    s

theorem seq_strict_mono (s : StreamSt) : s.seq < (appendChange s).seq := by
  simp [appendChange]

theorem generation_change_on_truncation (s : StreamSt) (cleanShutdown : Bool) :
    (recoverStream s cleanShutdown true).generation > s.generation ∧
    (recoverStream s cleanShutdown true).pendingGenerationPublish = true := by
  simp [recoverStream]

theorem generation_change_invalidates_old_cursor (s : StreamSt) (cleanShutdown : Bool) (afterSeq : Nat) :
    let t := recoverStream s cleanShutdown true
    checkCursor s.generation t.generation afterSeq t.minChangesSeq = .generationChanged := by
  simp only [recoverStream, Bool.or_true, ↓reduceIte]
  exact cursor_generation_mismatch s.generation (s.generation + 1) afterSeq s.minChangesSeq (by omega)

theorem trim_guards_stale_cursor (s : StreamSt) (newMin afterSeq : Nat)
    (hinc : newMin > s.minChangesSeq) (hstale : afterSeq + 1 < newMin) :
    let t := trimChanges s newMin
    checkCursor t.generation t.generation afterSeq t.minChangesSeq = .cursorExpired := by
  simp only [trimChanges, hinc, ↓reduceIte]
  exact cursor_expired_guards_trim s.generation afterSeq newMin hstale

/-! ## 2. Pure decision functions for leases, WAL checkpointing and authority selection -/

inductive ClaimProbe where
  | absent
  | present (sameContainer sameService : Bool) (holderAlive : Option Bool)
deriving DecidableEq, Repr, Hashable, Inhabited

inductive TakeoverDecision where
  | takeover
  | self
  | reset
  | observe
deriving DecidableEq, Repr, Hashable, Inhabited

def TakeoverDecision.name : TakeoverDecision → String
  | .takeover => "takeover"
  | .self => "self"
  | .reset => "reset"
  | .observe => "observe"

/-- Pure model of `covey.state.lease.decide_takeover(highest_claim, hb_state, self_id, observed_mono, ttl)`. -/
def decideTakeover (claim : ClaimProbe) (hbReadError : Bool) (observed ttl : Nat) : TakeoverDecision :=
  match claim with
  | .absent => .takeover
  | .present sameContainer sameService holderAlive =>
    if sameContainer && sameService then .self
    else if sameContainer && holderAlive == some false then .takeover
    else if hbReadError then .reset
    else if observed ≥ ttl then .takeover
    else .observe

theorem takeover_resets_on_hb_read_error (sameContainer sameService : Bool) (holderAlive : Option Bool)
    (observed ttl : Nat)
    (hNotSelf : !(sameContainer && sameService) = true)
    (hNotDeadSame : !(sameContainer && holderAlive == some false) = true) :
    decideTakeover (.present sameContainer sameService holderAlive) true observed ttl = .reset := by
  simp only [decideTakeover]
  cases sameContainer <;> cases sameService <;> cases holderAlive <;> simp_all

theorem takeover_waits_before_ttl (sameContainer sameService : Bool) (holderAlive : Option Bool)
    (observed ttl : Nat)
    (hNotSelf : !(sameContainer && sameService) = true)
    (hNotDeadSame : !(sameContainer && holderAlive == some false) = true)
    (hlt : observed < ttl) :
    decideTakeover (.present sameContainer sameService holderAlive) false observed ttl = .observe := by
  have hge : ¬(observed ≥ ttl) := Nat.not_le.mpr hlt
  simp only [decideTakeover]
  cases sameContainer <;> cases sameService <;> cases holderAlive <;> simp_all

inductive LeaseState where
  | healthy
  | degradedQuota
  | degradedIo
  | catchingUp
  | degradedRo
  | unclaimedRo
  | fenced
  | observing
  | recovering
  | draining
deriving DecidableEq, Repr, Hashable, Inhabited

def LeaseState.all : List LeaseState :=
  [.healthy, .degradedQuota, .degradedIo, .catchingUp, .degradedRo, .unclaimedRo,
   .fenced, .observing, .recovering, .draining]

def LeaseState.name : LeaseState → String
  | .healthy => "healthy"
  | .degradedQuota => "degraded_quota"
  | .degradedIo => "degraded_io"
  | .catchingUp => "catching_up"
  | .degradedRo => "degraded_ro"
  | .unclaimedRo => "unclaimed_ro"
  | .fenced => "fenced"
  | .observing => "observing"
  | .recovering => "recovering"
  | .draining => "draining"

def LeaseState.isWritable : LeaseState → Bool
  | .healthy | .degradedQuota | .degradedIo | .catchingUp => true
  | _ => false

inductive WriteGateDecision where
  | allow
  | enterRo
  | rejectDegradedRo
  | rejectUnclaimedRo
  | fenced
  | rejectNotReady
deriving DecidableEq, Repr, Hashable, Inhabited

def WriteGateDecision.name : WriteGateDecision → String
  | .allow => "allow"
  | .enterRo => "enter_ro"
  | .rejectDegradedRo => "reject_degraded_ro"
  | .rejectUnclaimedRo => "reject_unclaimed_ro"
  | .fenced => "fenced"
  | .rejectNotReady => "reject_not_ready"

/-- Pure model of `covey.state.lease.write_gate(now_mono, last_hb_start_mono, isolation_ro_s, lease_state)`. -/
def writeGate (nowMono lastHbStart isolationRo : Nat) (state : LeaseState) : WriteGateDecision :=
  match state with
  | .fenced => .fenced
  | .unclaimedRo => .rejectUnclaimedRo
  | .degradedRo => .rejectDegradedRo
  | .observing | .recovering | .draining => .rejectNotReady
  | .healthy | .degradedQuota | .degradedIo | .catchingUp =>
    if lastHbStart == 0 || nowMono ≥ lastHbStart + isolationRo then .enterRo
    else .allow

theorem write_gate_allow_implies_fresh (nowMono lastHbStart isolationRo : Nat) (state : LeaseState)
    (h : writeGate nowMono lastHbStart isolationRo state = .allow) :
    state.isWritable = true ∧ lastHbStart > 0 ∧ nowMono < lastHbStart + isolationRo := by
  cases state <;> simp [writeGate, LeaseState.isWritable] at h ⊢ <;> omega

theorem write_gate_blocks_ro_and_fenced (nowMono lastHbStart isolationRo : Nat) :
    writeGate nowMono lastHbStart isolationRo .degradedRo = .rejectDegradedRo ∧
    writeGate nowMono lastHbStart isolationRo .unclaimedRo = .rejectUnclaimedRo ∧
    writeGate nowMono lastHbStart isolationRo .fenced = .fenced := by
  simp [writeGate]

def truncateBytes : Nat := 16 * 1024 * 1024
def truncateIdle : Nat := 60

inductive CheckpointDecision where
  | truncate
  | none
deriving DecidableEq, Repr, Hashable, Inhabited

def CheckpointDecision.name : CheckpointDecision → String
  | .truncate => "truncate"
  | .none => "none"

/-- Pure model of `covey.state.wal_ship.decide_checkpoint(shipped_offset, wal_end_offset, wal_bytes, idle_s, snapshot_pin)`. -/
def decideCheckpoint (shippedOffset walEndOffset walBytes idleS : Nat) (snapshotPin : Bool) : CheckpointDecision :=
  if snapshotPin then .none
  else if shippedOffset < walEndOffset then .none
  else if walBytes == 0 then .none
  else if walBytes ≥ truncateBytes || idleS ≥ truncateIdle then .truncate
  else .none

theorem checkpoint_never_truncates_unshipped (shipped walEnd walBytes idleS : Nat) (pin : Bool)
    (h : decideCheckpoint shipped walEnd walBytes idleS pin = .truncate) :
    pin = false ∧ walEnd ≤ shipped ∧ walBytes > 0 := by
  unfold decideCheckpoint at h
  cases pin
  · simp only [Bool.false_eq_true, ↓reduceIte] at h
    by_cases hlt : shipped < walEnd
    · simp [hlt] at h
    · simp only [hlt, ↓reduceIte] at h
      by_cases hz : walBytes == 0
      · simp [hz] at h
      · have hpos : walBytes > 0 := by
          cases walBytes with
          | zero => simp at hz
          | succ n => omega
        exact ⟨rfl, Nat.le_of_not_lt hlt, hpos⟩
  · simp at h

/-- Pure model of `covey.state.recover.pick_authority(claims_desc, manifests_map)`: highest epoch in `claims` whose
manifest is valid. -/
def pickAuthority (claims : List Nat) (validEpochs : List Nat) : Option Nat :=
  (claims.eraseDups.mergeSort (· ≥ ·)).find? (fun ep => validEpochs.contains ep)

theorem pick_authority_valid (claims validEpochs : List Nat) (ep : Nat)
    (h : pickAuthority claims validEpochs = some ep) :
    ep ∈ validEpochs := by
  unfold pickAuthority at h
  have hpred := List.find?_some h
  exact List.contains_iff_mem.mp hpred

/-! ## 3. WAL shipping, short-window `snapshot_pin`, `NO_CKPT_ON_CLOSE` and cross-epoch chain continuity -/

structure WalCfg where
  /-- Buggy variant 1: allows PASSIVE/TRUNCATE checkpointing while degraded with unshipped frames. -/
  allowPassiveWhenDegraded : Bool := false
  /-- Buggy variant 4: omits `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`, checkpointing on close while degraded. -/
  implicitCkptOnClose : Bool := false
  /-- Buggy variant 5: takes a mid-cycle snapshot without cycle-boundary TRUNCATE and drops earlier frames. -/
  midCyclePartialReplay : Bool := false
deriving DecidableEq, Repr, Hashable

structure WalSt where
  walEnd : Nat := 0
  shipped : Nat := 0
  walCycle : Nat := 1
  snapshotPin : Bool := false
  awaitingHeader : Bool := true
  nfsOk : Bool := true
  closed : Bool := false
  /-- Number of committed local frames overwritten/checkpointed before shipping to the replica. -/
  lostFrames : Nat := 0
  /-- Set when a snapshot/WAL chain cannot replay cleanly from a cycle boundary. -/
  chainBroken : Bool := false
deriving DecidableEq, Repr, Hashable

def walSteps (cfg : WalCfg) (s : WalSt) : List (String × WalSt) :=
  if s.closed then
    -- Reopen after clean or degraded close: restores clean header boundary when no unshipped frames were lost.
    [("reopen after close", { s with closed := false, snapshotPin := false })]
  else
    let writeFrame : List (String × WalSt) :=
      if s.walEnd < 3 then
        [("db writes a committed WAL frame", { s with walEnd := s.walEnd + 1 })]
      else []
    let shipFrame : List (String × WalSt) :=
      if s.nfsOk && s.shipped < s.walEnd then
        [("shipper uploads next verified WAL frame",
          { s with shipped := s.shipped + 1, awaitingHeader := false })]
      else []
    let toggleNfs : List (String × WalSt) :=
      if s.nfsOk then [("nfs degrades (EDQUOT/EIO)", { s with nfsOk := false })]
      else [("nfs recovers", { s with nfsOk := true })]
    let safeTruncate : List (String × WalSt) :=
      if !s.snapshotPin && s.walEnd > 0 && s.shipped == s.walEnd && s.walCycle < 3 then
        [("cycle-boundary TRUNCATE after full ship",
          { s with walEnd := 0, shipped := 0, walCycle := s.walCycle + 1, awaitingHeader := true })]
      else []
    let pinCopy : List (String × WalSt) :=
      if !s.snapshotPin && s.walEnd == 0 && s.awaitingHeader then
        [("snapshot pins main DB at cycle boundary (<1s copy)", { s with snapshotPin := true })]
      else if s.snapshotPin then
        [("snapshot releases pin in finally", { s with snapshotPin := false })]
      else []
    let closeDb : List (String × WalSt) :=
      if cfg.implicitCkptOnClose && !s.nfsOk && s.shipped < s.walEnd then
        [("close while degraded triggers implicit checkpoint, wiping unshipped WAL frames",
          { s with closed := true, lostFrames := s.lostFrames + (s.walEnd - s.shipped), walEnd := 0, shipped := 0 })]
      else
        [("close keeps unshipped WAL intact (NO_CKPT_ON_CLOSE)", { s with closed := true })]
    let bugPassive : List (String × WalSt) :=
      if cfg.allowPassiveWhenDegraded && !s.nfsOk && s.shipped < s.walEnd then
        [("buggy PASSIVE checkpoint runs while degraded, overwriting unshipped frames",
          { s with
              lostFrames := s.lostFrames + (s.walEnd - s.shipped),
              walEnd := 0,
              shipped := 0,
              walCycle := s.walCycle + 1,
              awaitingHeader := true })]
      else []
    let bugMidCycle : List (String × WalSt) :=
      if cfg.midCyclePartialReplay && !s.snapshotPin && s.walEnd > 0 && s.shipped < s.walEnd then
        [("buggy mid-cycle backup splices partial WAL tail without cycle header",
          { s with chainBroken := true })]
      else []
    writeFrame ++ shipFrame ++ toggleNfs ++ safeTruncate ++ pinCopy ++ closeDb ++ bugPassive ++ bugMidCycle

def walSafe (s : WalSt) : Bool :=
  s.lostFrames == 0 && !s.chainBroken && s.shipped ≤ s.walEnd

def checkWal (cfg : WalCfg) (depth : Nat := 10) : Option (List String × WalSt) × Nat :=
  explore (walSteps cfg) walSafe {} depth

/-- After recovery finishes on a clean cycle boundary, writes and shipping can immediately proceed. -/
def postRecoveryInit (nextCycle : Nat) : WalSt :=
  { walEnd := 0, shipped := 0, walCycle := nextCycle, snapshotPin := false,
    awaitingHeader := true, nfsOk := true, closed := false, lostFrames := 0, chainBroken := false }

theorem liveness_after_recovery (nextCycle : Nat) :
    let s0 := postRecoveryInit nextCycle
    walSafe s0 = true ∧
    ∃ s1, ("db writes a committed WAL frame", s1) ∈ walSteps {} s0 ∧
      ∃ s2, ("shipper uploads next verified WAL frame", s2) ∈ walSteps {} s1 ∧
        s2.shipped = 1 ∧ walSafe s2 = true := by
  refine ⟨by simp [postRecoveryInit, walSafe], ?_⟩
  refine ⟨{ postRecoveryInit nextCycle with walEnd := 1 }, by simp [postRecoveryInit, walSteps], ?_⟩
  refine ⟨{ postRecoveryInit nextCycle with walEnd := 1, shipped := 1, awaitingHeader := false },
    by simp [postRecoveryInit, walSteps], rfl, by simp [postRecoveryInit, walSafe]⟩

/-! ## 4. Immutable epochs, dual-slot heartbeats and 45s/60s split-brain fencing (`covey/state/lease.py`) -/

/-- Discrete clock ticks in 15-second units:
`negCacheTicks = 2` (30s NFS `acdirmax`), `isolationTicks = 3` (45s DB write gate), `ttlTicks = 4` (60s takeover window). -/
def negCacheTicks : Nat := 2
def isolationTicks : Nat := 3
def ttlTicks : Nat := 4

inductive WriterMode where
  | idle
  | observing
  | writable
  | degradedRo
  | unclaimedRo
  | fenced
deriving DecidableEq, Repr, Hashable, Inhabited

structure Writer where
  epoch : Nat := 0
  mode : WriterMode := .idle
  lastHbStart : Nat := 0
  hbOk : Bool := true
  obsEpoch : Nat := 0
  obsStart : Nat := 0
  obsHbSeq : Nat := 0
  /-- Cached negative dentry saying `ep-<epoch+1>.claim` does not exist until this tick. -/
  negCacheUntil : Nat := 0
  /-- In-flight write to a shared manifest (only possible in the buggy `sharedManifest` variant). -/
  lateManifestPending : Bool := false
deriving DecidableEq, Repr, Hashable

structure LeaseCfg where
  /-- Buggy variant 3: overwrites a single shared `manifest.json` instead of immutable `ep-<E>/manifest.json`. -/
  sharedManifest : Bool := false
  /-- Buggy variant 6: allows writes under quota exhaustion even when `.hb` freezes past 60s and relies on 30s neg cache. -/
  allowQuotaWriteWithoutHbOrRo : Bool := false
deriving DecidableEq, Repr, Hashable

structure LeaseSt where
  now : Nat := 1
  highestClaim : Nat := 0
  hbSeq : Nat := 0
  manifestOwnerEpoch : Nat := 0
  w0 : Writer := {}
  w1 : Writer := {}
  splitBrain : Bool := false
  staleOverwrite : Bool := false
deriving DecidableEq, Repr, Hashable

def LeaseSt.getW (s : LeaseSt) (i : Nat) : Writer := if i == 0 then s.w0 else s.w1

def LeaseSt.setW (s : LeaseSt) (i : Nat) (w : Writer) : LeaseSt :=
  if i == 0 then { s with w0 := w } else { s with w1 := w }

/-- Whether writer `w` would be permitted to commit a write at time `now` under `cfg`. -/
def writerCanWrite (cfg : LeaseCfg) (now : Nat) (w : Writer) : Bool :=
  match w.mode with
  | .writable =>
    if cfg.allowQuotaWriteWithoutHbOrRo then true
    else w.lastHbStart > 0 && now < w.lastHbStart + isolationTicks
  | _ => false

def leaseSteps (cfg : LeaseCfg) (s : LeaseSt) : List (String × LeaseSt) :=
  let tick : List (String × LeaseSt) :=
    if s.now < 7 then
      let s' := { s with now := s.now + 1 }
      [("clock advances 15s", s')]
    else []
  let perWriter (i : Nat) : List (String × LeaseSt) :=
    let w := s.getW i
    let other := s.getW (1 - i)
    -- Initial boot or unclaimed_ro retry: start observing current highest claim.
    let startObs : List (String × LeaseSt) :=
      if (w.mode == .idle || w.mode == .unclaimedRo) && s.highestClaim > 0 then
        [(s!"w{i} begins observing ep-{s.highestClaim}",
          s.setW i { w with mode := .observing, obsEpoch := s.highestClaim, obsStart := s.now, obsHbSeq := s.hbSeq })]
      else []
    -- Cold boot when disk is completely full (cannot even allocate .claim): must stay read-only unclaimed_ro.
    let bootUnclaimedRo : List (String × LeaseSt) :=
      if w.mode == .idle && s.highestClaim > 0 then
        [(s!"w{i} hits full disk on boot, enters unclaimed_ro",
          s.setW i { w with mode := .unclaimedRo })]
      else []
    -- First claim on empty replica, or takeover after 60s stationary heartbeat observation.
    let canTakeover : Bool :=
      (w.mode == .idle && s.highestClaim == 0) ||
      (w.mode == .observing && w.obsEpoch == s.highestClaim && w.obsHbSeq == s.hbSeq && s.now ≥ w.obsStart + ttlTicks)
    let claimNext : List (String × LeaseSt) :=
      if canTakeover && s.highestClaim < 3 then
        let newEp := s.highestClaim + 1
        let w' := { w with
          epoch := newEp,
          mode := .writable,
          lastHbStart := s.now,
          hbOk := true,
          negCacheUntil := s.now + negCacheTicks,
          lateManifestPending := false }
        let s' := (s.setW i w')
        [(s!"w{i} atomically claims ep-{newEp} and preallocates dual .hb slots",
          { s' with highestClaim := newEp, hbSeq := s.hbSeq + 1, manifestOwnerEpoch := newEp })]
      else []
    -- Observing writer sees heartbeat advance or a newer epoch -> resets observation timer.
    let refreshObs : List (String × LeaseSt) :=
      if w.mode == .observing && (w.obsEpoch != s.highestClaim || w.obsHbSeq != s.hbSeq) then
        [(s!"w{i} sees heartbeat/epoch move, resets 60s timer",
          s.setW i { w with obsEpoch := s.highestClaim, obsStart := s.now, obsHbSeq := s.hbSeq })]
      else []
    -- Heartbeat degradation (EIO/D-state/full-disk pwrite failure).
    let failHb : List (String × LeaseSt) :=
      if w.mode == .writable && w.hbOk then
        [(s!"w{i} heartbeat stalls on ep-{w.epoch}",
          s.setW i { w with hbOk := false, negCacheUntil := s.now + negCacheTicks })]
      else []
    -- Heartbeat renewal succeeds only while writer still owns the highest claim and hbOk is true.
    let renewHb : List (String × LeaseSt) :=
      if w.mode == .writable && w.hbOk && w.epoch == s.highestClaim && s.hbSeq < 6 && w.lastHbStart < s.now then
        let s' := s.setW i { w with lastHbStart := s.now }
        [(s!"w{i} renews dual-slot .hb on ep-{w.epoch}", { s' with hbSeq := s.hbSeq + 1 })]
      else []
    -- DB thread write attempt: checks 45s pure-memory write gate (unless buggy variant bypasses it).
    let attemptWrite : List (String × LeaseSt) :=
      if w.mode == .writable then
        if !cfg.allowQuotaWriteWithoutHbOrRo && s.now ≥ w.lastHbStart + isolationTicks then
          [(s!"w{i} write gate trips at 45s, enters degraded_ro",
            s.setW i { w with mode := .degradedRo })]
        else if cfg.allowQuotaWriteWithoutHbOrRo && !w.hbOk && s.now < w.negCacheUntil + ttlTicks then
          -- Buggy variant: ignores 45s write gate and relies on stale negative cache / quota bypass while another writer is writable.
          let concurrent := writerCanWrite cfg s.now other
          [(s!"w{i} commits write on ep-{w.epoch} without fresh .hb or degraded_ro",
            { s with splitBrain := s.splitBrain || concurrent })]
        else
          let concurrent := writerCanWrite cfg s.now other
          [(s!"w{i} commits write on ep-{w.epoch}",
            { s with splitBrain := s.splitBrain || concurrent })]
      else []
    -- Leaving degraded_ro MUST atomically claim ep-<E+1>.claim (piercing 30s negative dentry cache).
    let reclaimFromRo : List (String × LeaseSt) :=
      if w.mode == .degradedRo then
        if s.highestClaim > w.epoch then
          [(s!"w{i} tries ep-{w.epoch + 1}.claim from degraded_ro -> EEXIST, exits FENCED (78)",
            s.setW i { w with mode := .fenced })]
        else if s.highestClaim < 3 then
          let newEp := w.epoch + 1
          let w' := { w with
            epoch := newEp,
            mode := .writable,
            lastHbStart := s.now,
            hbOk := true,
            negCacheUntil := s.now + negCacheTicks }
          let s' := s.setW i w'
          [(s!"w{i} atomically claims ep-{newEp} to leave degraded_ro",
            { s' with highestClaim := newEp, hbSeq := s.hbSeq + 1, manifestOwnerEpoch := newEp })]
        else []
      else []
    -- Buggy shared-manifest variant: prepare a manifest RENAME before pause, land it late after a newer epoch wrote.
    let startSharedManifest : List (String × LeaseSt) :=
      if cfg.sharedManifest && w.mode == .writable && !w.lateManifestPending then
        [(s!"w{i} stages shared manifest write for ep-{w.epoch}",
          s.setW i { w with lateManifestPending := true })]
      else []
    let landSharedManifest : List (String × LeaseSt) :=
      if cfg.sharedManifest && w.lateManifestPending && w.epoch < s.manifestOwnerEpoch then
        [(s!"w{i} late RENAME overwrites newer ep-{s.manifestOwnerEpoch} shared manifest",
          { (s.setW i { w with lateManifestPending := false }) with staleOverwrite := true })]
      else []
    startObs ++ bootUnclaimedRo ++ claimNext ++ refreshObs ++ failHb ++ renewHb ++
      attemptWrite ++ reclaimFromRo ++ startSharedManifest ++ landSharedManifest
  tick ++ perWriter 0 ++ perWriter 1

/-- Safety invariant: never two concurrent writable primaries, never a stale manifest overwrite, and `unclaimed_ro` never writes. -/
def leaseSafe (cfg : LeaseCfg) (s : LeaseSt) : Bool :=
  let active := (if writerCanWrite cfg s.now s.w0 then 1 else 0) + (if writerCanWrite cfg s.now s.w1 then 1 else 0)
  !s.splitBrain && !s.staleOverwrite && active ≤ 1

def checkLease (cfg : LeaseCfg) (depth : Nat := 12) : Option (List String × LeaseSt) × Nat :=
  explore (leaseSteps cfg) (leaseSafe cfg) {} depth

/-- Pure arithmetic guarantee: whenever writer A's last heartbeat started at `tA` and writer B observed stationary
heartbeats starting at `tObs ≥ tA` for at least `ttlTicks` (60s), by the time B claims (`now ≥ tObs + 4`),
A's write gate (`now ≥ tA + 3`, 45s) has already tripped strictly earlier. -/
theorem ro_before_takeover_no_split_brain (tA tObs now : Nat)
    (hObs : tObs ≥ tA) (hTakeover : now ≥ tObs + ttlTicks) (st : LeaseState) (hw : st.isWritable = true) :
    writeGate now tA isolationTicks st = .enterRo := by
  cases st <;> simp [LeaseState.isWritable] at hw
  all_goals
    simp only [writeGate]
    have hge : now ≥ tA + isolationTicks := by
      unfold ttlTicks isolationTicks at *
      omega
    simp [hge]

/-! ## 5. Idempotent `client_ops` ahead of optimistic-locking `expect_rev` -/

inductive OpOutcome where
  | applied (newRev : Nat)
  | replay (savedRev : Nat)
  | hashMismatch
  | conflict
deriving DecidableEq, Repr, Hashable

structure OpSt where
  entityRev : Nat := 1
  changesSeq : Nat := 0
  /-- Recorded `(reqHash, resultRev)` for the single tracked `op_id`. -/
  recorded : Option (Nat × Nat) := none
  appliedCount : Nat := 0
  spuriousConflict : Bool := false
deriving DecidableEq, Repr, Hashable

/-- Safe rule: check `client_ops` idempotency BEFORE checking `expect_rev` CAS. -/
def applyOpSafe (s : OpSt) (reqHash expectRev : Nat) : OpOutcome × OpSt :=
  match s.recorded with
  | some (savedHash, savedRev) =>
    if savedHash != reqHash then (.hashMismatch, s)
    else (.replay savedRev, s)
  | none =>
    if expectRev != s.entityRev then (.conflict, s)
    else
      let nextRev := s.entityRev + 1
      (.applied nextRev,
        { s with
          entityRev := nextRev,
          changesSeq := s.changesSeq + 1,
          recorded := some (reqHash, nextRev),
          appliedCount := s.appliedCount + 1 })

/-- Buggy variant 2: checks `expect_rev` CAS before `client_ops`, turning an idempotent retry into a conflict. -/
def applyOpCasFirst (s : OpSt) (reqHash expectRev : Nat) : OpOutcome × OpSt :=
  if expectRev != s.entityRev then
    let spurious := match s.recorded with
      | some (savedHash, _) => savedHash == reqHash
      | none => false
    (.conflict, { s with spuriousConflict := s.spuriousConflict || spurious })
  else
    match s.recorded with
    | some (savedHash, savedRev) =>
      if savedHash != reqHash then (.hashMismatch, s)
      else (.replay savedRev, s)
    | none =>
      let nextRev := s.entityRev + 1
      (.applied nextRev,
        { s with
          entityRev := nextRev,
          changesSeq := s.changesSeq + 1,
          recorded := some (reqHash, nextRev),
          appliedCount := s.appliedCount + 1 })

theorem idempotent_before_cas (s : OpSt) (reqHash savedRev expectRev : Nat)
    (hrec : s.recorded = some (reqHash, savedRev)) :
    applyOpSafe s reqHash expectRev = (.replay savedRev, s) := by
  simp [applyOpSafe, hrec]

theorem hash_mismatch_rejected (s : OpSt) (savedHash reqHash savedRev expectRev : Nat)
    (hrec : s.recorded = some (savedHash, savedRev)) (hne : savedHash ≠ reqHash) :
    applyOpSafe s reqHash expectRev = (.hashMismatch, s) := by
  simp [applyOpSafe, hrec, hne]

def opSteps (casFirst : Bool) (s : OpSt) : List (String × OpSt) :=
  let run := if casFirst then applyOpCasFirst else applyOpSafe
  [("client sends op (hash=1, expect_rev=1)", (run s 1 1).2),
   ("client sends mismatched op (hash=2, expect_rev=1)", (run s 2 1).2),
   ("peer advances entity_rev without this op_id",
     if s.entityRev < 3 then { s with entityRev := s.entityRev + 1, changesSeq := s.changesSeq + 1 } else s)]

def opSafe (s : OpSt) : Bool :=
  s.appliedCount ≤ 1 && !s.spuriousConflict

def checkOps (casFirst : Bool) (depth : Nat := 6) : Option (List String × OpSt) × Nat :=
  explore (opSteps casFirst) opSafe {} depth

end CoveyFormal.StateLog
