/**
 * 单实例归一化 EntityStore：
 * - 按实体主键与频道分桶订阅，单实体更新仅通知对应 ID 监听者（O(1) 复杂度）；
 * - 同一帧内多笔 delta / turn_step 经 requestAnimationFrame 批合派发；
 * - 管理全局唯一 rightRail 单槽互斥状态、工作标签栏与轻量化 optimisticOps。
 */
import {
  STATE_LOOK,
  WS_ENTITY_TYPES,
  type BootstrapPayload,
  type CheckpointEntity,
  type HubApiError,
  type HubOpRequest,
  type HubOpResponse,
  type PageOpEntity,
  type QuestionEntity,
  type ToneKey,
  type TopicDeskEntity,
  type TopicEntity,
  type TurnEntity,
  type TurnStepEntity,
  type WsEntityType,
  type WsServerFrame,
} from '@v2/shared';
import type { WsConnState } from '@v2/net';
import {
  OptimisticOpsManager,
  type InflightOpRecord,
  type OptimisticPatch,
  type OptimisticStoreTarget,
  type ReconcileOptions,
} from './optimisticOps';
import {
  buildAccountIndices,
  buildAllIndices,
  buildPageOpIndices,
  buildProjectIndices,
  buildQuestionIndices,
  buildTimerIndices,
  buildTopicIndices,
  buildTurnIndices,
  computeTopicTone,
  repositionTopicId,
  sameStringArray,
} from './reducer';
import {
  createInitialBridgeMeta,
  createInitialConnMeta,
  createInitialCursorMeta,
  createInitialMeta,
  createInitialShellUi,
  EMPTY_RIGHT_RAIL,
  MAX_WORK_TABS,
  type BridgeMeta,
  type ConnMeta,
  type CursorMeta,
  type DensityMode,
  type EntityRecordMap,
  type RightRailSlot,
  type RightRailState,
  type ShellUiState,
  type StoreIndices,
  type StoreMeta,
  type ThemeMode,
  type ThemePreference,
  type TurnLiveEntry,
  type WorkTab,
} from './schema';

export type StoreListener = () => void;

const EMPTY_STEPS: readonly TurnStepEntity[] = Object.freeze([]);
const EMPTY_IDS: readonly string[] = Object.freeze([]);
const DEFAULT_ACK_FALLBACK_MS = 15_000;
const TOPIC_STRUCTURAL_KEYS = new Set(['pinned_at', 'dismissed', 'custody', 'project_id', 'number']);
const DESK_STRUCTURAL_KEYS = new Set(['in_desk', 'closed']);

type TableSet = { [K in WsEntityType]: Map<string, EntityRecordMap[K]> };

function createEmptyTables(): TableSet {
  return {
    topic: new Map(),
    topic_desk: new Map(),
    project: new Map(),
    turn: new Map(),
    question: new Map(),
    checkpoint: new Map(),
    page_op: new Map(),
    timer: new Map(),
    account: new Map(),
    memory: new Map(),
    plugin: new Map(),
  };
}

function isValidTone(value: unknown): value is ToneKey {
  return typeof value === 'string' && Object.hasOwn(STATE_LOOK, value);
}

function buildUpsertedRecord(
  entity: WsEntityType,
  canonicalId: string,
  frameId: string,
  rev: number,
  existing: Record<string, unknown> | undefined,
  patch: Record<string, unknown> | undefined,
): Record<string, unknown> {
  const safePatch = patch ?? {};
  if (existing) {
    const merged: Record<string, unknown> = {
      ...existing,
      ...safePatch,
      id: existing.id ?? frameId,
      rev,
    };
    if (entity === 'topic' || entity === 'project') {
      merged.tone = isValidTone(merged.tone)
        ? merged.tone
        : isValidTone(existing.tone)
          ? existing.tone
          : 'idle';
    }
    if (entity === 'topic_desk') {
      merged.topic_id = canonicalId;
    }
    return merged;
  }

  switch (entity) {
    case 'topic': {
      const tone = isValidTone(safePatch.tone) ? safePatch.tone : 'idle';
      return {
        number: null,
        title: '',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: 0,
        ...safePatch,
        tone,
        id: canonicalId,
        rev,
      };
    }
    case 'topic_desk':
      return {
        id: frameId,
        in_desk: false,
        custody: 'owner',
        unread: false,
        closed: false,
        updated_at: 0,
        ...safePatch,
        topic_id: canonicalId,
        rev,
      };
    case 'project': {
      const tone = isValidTone(safePatch.tone) ? safePatch.tone : 'idle';
      return {
        title: '',
        mode: 'project',
        status: 'active',
        pending_count: 0,
        running_count: 0,
        updated_at: 0,
        ...safePatch,
        tone,
        id: canonicalId,
        rev,
      };
    }
    case 'turn':
      return {
        job_key: canonicalId,
        topic_id: '',
        track: 0,
        status: 'queued',
        started_at: 0,
        ...safePatch,
        id: canonicalId,
        rev,
      };
    case 'question':
      return {
        token: canonicalId,
        topic_id: '',
        project_id: null,
        title: '',
        status: 'open',
        created_at: 0,
        ...safePatch,
        id: canonicalId,
        rev,
      };
    case 'checkpoint':
      return {
        job_key: canonicalId,
        topic_id: '',
        phase: '',
        next_step: null,
        plan: [],
        updated_at: 0,
        ...safePatch,
        id: canonicalId,
        rev,
      };
    case 'page_op':
      return {
        op_id: canonicalId,
        n: 0,
        kind: '',
        topic_id: '',
        payload: {},
        state: 'accepted',
        message: null,
        created_at: 0,
        updated_at: 0,
        finished_at: null,
        ...safePatch,
        id: canonicalId,
        rev,
      };
    default:
      return { ...safePatch, id: canonicalId, rev };
  }
}

function isStructuralPatch(patch: OptimisticPatch | undefined): boolean {
  if (!patch) return false;
  if (patch.entity === 'topic') {
    return Object.keys(patch.fields).some((k) => TOPIC_STRUCTURAL_KEYS.has(k));
  }
  if (patch.entity === 'topic_desk') {
    return Object.keys(patch.fields).some((k) => DESK_STRUCTURAL_KEYS.has(k));
  }
  return false;
}

export class EntityStore implements OptimisticStoreTarget {
  private bridgeMeta: BridgeMeta = createInitialBridgeMeta();
  private connMeta: ConnMeta = createInitialConnMeta();
  private cursorMeta: CursorMeta = createInitialCursorMeta();
  private meta: StoreMeta = createInitialMeta();
  private tables: TableSet = createEmptyTables();
  private readonly entityVersions = new Map<string, number>();
  private readonly tombstones = new Map<string, number>();
  private readonly topicDeskAliases = new Map<string, string>();
  private readonly topicToneCache = new Map<string, ToneKey>();
  private timersSupported = false;
  private readonly overlayCache = new Map<
    string,
    { entityVer: number; overlayVer: number; value: unknown }
  >();
  private readonly turnLive = new Map<string, TurnLiveEntry>();
  private readonly turnSteps = new Map<string, readonly TurnStepEntity[]>();
  private indices: StoreIndices = buildAllIndices({
    topics: this.tables.topic,
    topicDesks: this.tables.topic_desk,
    projects: this.tables.project,
    turns: this.tables.turn,
    questions: this.tables.question,
    pageOps: this.tables.page_op,
    accounts: this.tables.account,
    timers: this.tables.timer,
  });
  private rightRail: RightRailState = EMPTY_RIGHT_RAIL;
  private ui: ShellUiState;
  private readonly optimistic = new OptimisticOpsManager();

  private readonly listeners = new Map<string, Set<StoreListener>>();
  private readonly dirtyKeys = new Set<string>();
  private flushScheduled = false;
  private rafId: number | null = null;
  private fallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private ackFallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly ackFallbackMs: number;

  constructor(
    initialTheme: ThemeMode = 'light',
    opts?: {
      ackFallbackMs?: number;
      initialThemePreference?: ThemePreference;
      initialDensity?: DensityMode;
    },
  ) {
    this.ui = createInitialShellUi(
      initialTheme,
      opts?.initialThemePreference ?? initialTheme,
      opts?.initialDensity ?? 'comfortable',
    );
    this.ackFallbackMs = opts?.ackFallbackMs ?? DEFAULT_ACK_FALLBACK_MS;
  }

  dispose(): void {
    this.cancelScheduledFlush();
    if (this.ackFallbackTimer !== null) {
      clearTimeout(this.ackFallbackTimer);
      this.ackFallbackTimer = null;
    }
    this.dirtyKeys.clear();
  }

  // ── 精细频道订阅与批合/同步派发 ───────────────────────────────────────────

  subscribeKey(key: string, listener: StoreListener): () => void {
    let bucket = this.listeners.get(key);
    if (!bucket) {
      bucket = new Set();
      this.listeners.set(key, bucket);
    }
    bucket.add(listener);
    return () => {
      const current = this.listeners.get(key);
      if (!current) return;
      current.delete(listener);
      if (current.size === 0) this.listeners.delete(key);
    };
  }

  subscribeEntity(entity: WsEntityType, id: string, listener: StoreListener): () => void {
    return this.subscribeKey(`entity:${entity}:${id}`, listener);
  }

  private cancelScheduledFlush(): void {
    this.flushScheduled = false;
    if (this.rafId !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this.fallbackTimer !== null) {
      clearTimeout(this.fallbackTimer);
      this.fallbackTimer = null;
    }
  }

  private markDirty(key: string): void {
    this.dirtyKeys.add(key);
    if (this.flushScheduled) return;
    this.flushScheduled = true;
    if (typeof requestAnimationFrame === 'function') {
      this.rafId = requestAnimationFrame(() => this.flush());
      this.fallbackTimer = setTimeout(() => this.flush(), 50);
    } else {
      queueMicrotask(() => this.flush());
    }
  }

  private markDirtyImmediate(...keys: string[]): void {
    for (const key of keys) {
      this.dirtyKeys.add(key);
    }
    this.flush();
  }

  /** 立即冲刷当前所有脏频道（同一帧每个监听函数最多被唤醒一次，单个监听异常不影响其余监听）。 */
  flush(): void {
    this.cancelScheduledFlush();
    if (this.dirtyKeys.size === 0) return;
    const keys = Array.from(this.dirtyKeys);
    this.dirtyKeys.clear();

    const toNotify = new Set<StoreListener>();
    for (const key of keys) {
      const bucket = this.listeners.get(key);
      if (!bucket) continue;
      for (const listener of bucket) {
        toNotify.add(listener);
      }
    }
    for (const listener of toNotify) {
      try {
        listener();
      } catch (err) {
        console.error('[EntityStore] 订阅监听执行异常', err);
      }
    }
  }

  // ── 快照读取器（全部保证未变更时引用稳定，供 useSyncExternalStore 直接使用） ──

  getMeta(): StoreMeta {
    return this.meta;
  }

  getConnMeta(): ConnMeta {
    return this.connMeta;
  }

  getCursorMeta(): CursorMeta {
    return this.cursorMeta;
  }

  getBridgeMeta(): BridgeMeta {
    return this.bridgeMeta;
  }

  getSeq(): number {
    return this.cursorMeta.seq;
  }

  getOp(opId: string): InflightOpRecord | undefined {
    return this.optimistic.get(opId);
  }

  getEntityVersion(entity: WsEntityType, id: string): number {
    return this.entityVersions.get(`${entity}:${id}`) ?? 0;
  }

  getRawEntity<K extends WsEntityType>(entity: K, id: string): EntityRecordMap[K] | undefined {
    return this.tables[entity].get(id);
  }

  getEntity<K extends WsEntityType>(entity: K, id: string): EntityRecordMap[K] | undefined {
    const raw = this.tables[entity].get(id);
    const cacheKey = `${entity}:${id}`;
    if (!raw) {
      if (
        entity === 'topic_desk' &&
        this.optimistic.hasActiveOverlayFor('topic_desk', id) &&
        this.tables.topic.has(id)
      ) {
        const topic = this.tables.topic.get(id)!;
        const overlayVer = this.optimistic.getEntityOverlayVersion('topic_desk', id);
        const entityVer = this.entityVersions.get(`topic:${id}`) ?? 0;
        const cached = this.overlayCache.get(cacheKey);
        if (cached && cached.entityVer === entityVer && cached.overlayVer === overlayVer) {
          return cached.value as EntityRecordMap[K];
        }
        const synthesized: TopicDeskEntity = {
          id,
          topic_id: id,
          in_desk: !topic.dismissed && topic.custody === 'owner',
          custody: topic.custody,
          unread: topic.unread,
          closed: false,
          updated_at: topic.updated_at,
          rev: 0,
        };
        const overlaid = this.optimistic.applyOverlay(
          'topic_desk',
          id,
          synthesized as unknown as Record<string, unknown>,
        ) as unknown as EntityRecordMap[K];
        this.overlayCache.set(cacheKey, { entityVer, overlayVer, value: overlaid });
        return overlaid;
      }
      return undefined;
    }
    const overlayVer = this.optimistic.getEntityOverlayVersion(entity, id);
    if (overlayVer === 0) return raw;

    const entityVer = this.entityVersions.get(cacheKey) ?? 0;
    const cached = this.overlayCache.get(cacheKey);
    if (cached && cached.entityVer === entityVer && cached.overlayVer === overlayVer) {
      return cached.value as EntityRecordMap[K];
    }
    const overlaid = this.optimistic.applyOverlay(
      entity,
      id,
      raw as unknown as Record<string, unknown>,
    ) as unknown as EntityRecordMap[K];
    this.overlayCache.set(cacheKey, { entityVer, overlayVer, value: overlaid });
    return overlaid;
  }

  getTopicIdByNumber(num: number): string | undefined {
    if (!Number.isFinite(num) || num < 1) return undefined;
    return this.indices.byNumber.get(Math.trunc(num));
  }

  getDeskTopicIds(): readonly string[] {
    return this.indices.deskTopicIds;
  }

  getPinnedTopicIds(): readonly string[] {
    return this.indices.pinnedTopicIds;
  }

  getAllTopicIds(): readonly string[] {
    return this.indices.allTopicIds;
  }

  getProjectIds(): readonly string[] {
    return this.indices.projectIds;
  }

  getProjectTopicIds(projectId: string): readonly string[] {
    return this.indices.projectTopicIds.get(projectId) ?? EMPTY_IDS;
  }

  getTopicTurnIds(topicId: string): readonly string[] {
    return this.indices.topicTurnIds.get(topicId) ?? EMPTY_IDS;
  }

  getPendingQuestionIds(): readonly string[] {
    return this.indices.pendingQuestionIds;
  }

  getTopicQuestionIds(topicId: string): readonly string[] {
    return this.indices.topicQuestionIds.get(topicId) ?? EMPTY_IDS;
  }

  getTopicPageOpIds(topicId: string): readonly string[] {
    return this.indices.topicPageOpIds.get(topicId) ?? EMPTY_IDS;
  }

  getAllPageOpIds(): readonly string[] {
    return this.indices.allPageOpIds;
  }

  getAccountIds(): readonly string[] {
    return this.indices.accountIds;
  }

  getTimerIds(): readonly string[] {
    return this.indices.timerIds;
  }

  isTimersSupported(): boolean {
    return this.timersSupported;
  }

  getTopicTone(topicId: string): ToneKey {
    const cached = this.topicToneCache.get(topicId);
    if (cached) return cached;
    const computed = this.computeTopicToneFromTables(topicId);
    this.topicToneCache.set(topicId, computed);
    return computed;
  }

  getActiveRunIds(): readonly string[] {
    return this.indices.activeRunIds;
  }

  getTurnLive(jobKey: string): TurnLiveEntry | undefined {
    return this.turnLive.get(jobKey);
  }

  getTurnSteps(jobKey: string): readonly TurnStepEntity[] {
    return this.turnSteps.get(jobKey) ?? EMPTY_STEPS;
  }

  getRightRail(): RightRailState {
    return this.rightRail;
  }

  getShellUi(): ShellUiState {
    return this.ui;
  }

  getInflightOps(): readonly InflightOpRecord[] {
    return this.optimistic.getAll();
  }

  // ── 服务端状态写入：Bootstrap / Delta / TurnLive / TurnStep / ConnState ────

  private updateMetaSlices(
    connPatch?: Partial<ConnMeta>,
    cursorPatch?: Partial<CursorMeta>,
    immediate = false,
  ): void {
    let connChanged = false;
    let cursorChanged = false;

    if (connPatch) {
      const nextConn: ConnMeta = { ...this.connMeta, ...connPatch };
      if (
        nextConn.connState !== this.connMeta.connState ||
        nextConn.graceUntil !== this.connMeta.graceUntil ||
        nextConn.hubRev !== this.connMeta.hubRev ||
        nextConn.bootstrapped !== this.connMeta.bootstrapped ||
        nextConn.resyncAttempts !== this.connMeta.resyncAttempts ||
        nextConn.resyncError !== this.connMeta.resyncError
      ) {
        this.connMeta = nextConn;
        connChanged = true;
      }
    }

    if (cursorPatch) {
      const nextCursor: CursorMeta = { ...this.cursorMeta, ...cursorPatch };
      if (
        nextCursor.botId !== this.cursorMeta.botId ||
        nextCursor.generation !== this.cursorMeta.generation ||
        nextCursor.seq !== this.cursorMeta.seq ||
        nextCursor.headSeq !== this.cursorMeta.headSeq ||
        nextCursor.minSeq !== this.cursorMeta.minSeq ||
        nextCursor.bootstrapEpoch !== this.cursorMeta.bootstrapEpoch
      ) {
        this.cursorMeta = nextCursor;
        cursorChanged = true;
      }
    }

    if (!connChanged && !cursorChanged) return;
    this.meta = { ...this.cursorMeta, ...this.connMeta };
    if (connChanged) this.markDirty('conn');
    if (cursorChanged) this.markDirty('cursor');
    this.markDirty('meta');
    if (immediate) this.flush();
  }

  setConnState(
    connState: WsConnState,
    info?: { graceUntil?: number; attempts?: number; error?: string },
  ): void {
    const nextGrace = info?.graceUntil ?? this.connMeta.graceUntil;
    const nextAttempts = info?.attempts ?? this.connMeta.resyncAttempts;
    const nextError = info && 'error' in info ? info.error : this.connMeta.resyncError;
    this.updateMetaSlices(
      {
        connState,
        graceUntil: nextGrace,
        resyncAttempts: nextAttempts,
        resyncError: nextError,
      },
      undefined,
      true,
    );
    this.refreshAckFallbackTimer();
  }

  applyBootstrap(payload: BootstrapPayload): void {
    const generationChanged =
      Boolean(this.cursorMeta.generation) && this.cursorMeta.generation !== payload.generation;
    const prevIds = new Map<WsEntityType, Set<string>>();
    for (const type of WS_ENTITY_TYPES) {
      prevIds.set(type, new Set(this.tables[type].keys()));
    }

    const nextTables = createEmptyTables();
    this.topicDeskAliases.clear();
    // applyBootstrap 为全量权威屏障且推进游标，同代/跨代均应清空历史墓碑防存活实体后续增量被误拒。
    this.tombstones.clear();

    const put = <K extends WsEntityType>(type: K, list?: readonly EntityRecordMap[K][]): void => {
      if (!list) return;
      for (const item of list) {
        if (type === 'topic_desk') {
          const desk = item as TopicDeskEntity;
          const key = desk.topic_id || desk.id;
          nextTables.topic_desk.set(key, { ...desk, topic_id: key });
          if (desk.id && desk.id !== key) {
            this.topicDeskAliases.set(desk.id, key);
          }
        } else {
          nextTables[type].set(item.id, item);
        }
      }
    };

    put('topic', payload.desk_topics);
    put('topic_desk', payload.topic_desks);
    put('project', payload.projects_summary);
    put('question', payload.pending_questions);
    put('turn', payload.active_runs);
    put('checkpoint', payload.checkpoints);
    put('page_op', payload.page_ops);
    put('timer', payload.timers);
    put('account', payload.accounts);
    put('memory', payload.memories);
    put('plugin', payload.plugins);

    this.tables = nextTables;
    this.overlayCache.clear();

    const nextTimersSupported = Array.isArray(payload.timers);
    if (nextTimersSupported !== this.timersSupported) {
      this.timersSupported = nextTimersSupported;
      this.markDirty('index:timersSupported');
    }

    if (payload.bridge !== undefined) {
      this.bridgeMeta = {
        bridge: payload.bridge,
        receivedAt: Date.now(),
      };
      this.markDirty('bridge');
    }

    // 清理旧代或已不在活跃运行集中的 turnLive；同代与跨代重取均清空 turnSteps 并标脏，配合页面以 after_seq=0 重拉最新步骤态。
    const activeJobKeys = new Set<string>();
    if (payload.active_runs) {
      for (const run of payload.active_runs) {
        if (run.job_key) activeJobKeys.add(run.job_key);
      }
    }
    for (const jobKey of Array.from(this.turnLive.keys())) {
      if (generationChanged || !activeJobKeys.has(jobKey)) {
        this.turnLive.delete(jobKey);
        this.markDirty(`turnLive:${jobKey}`);
      }
    }
    for (const jobKey of Array.from(this.turnSteps.keys())) {
      this.turnSteps.delete(jobKey);
      this.markDirty(`turnSteps:${jobKey}`);
    }

    for (const type of WS_ENTITY_TYPES) {
      const oldSet = prevIds.get(type) ?? new Set<string>();
      const newMap = this.tables[type];
      for (const id of newMap.keys()) {
        this.bumpEntityVersion(type, id);
      }
      for (const id of oldSet) {
        if (!newMap.has(id)) {
          this.bumpEntityVersion(type, id);
        }
      }
    }

    this.updateMetaSlices(
      {
        hubRev: payload.hub_rev ?? this.connMeta.hubRev,
        bootstrapped: true,
      },
      {
        botId: payload.bot_id ?? this.cursorMeta.botId,
        generation: payload.generation,
        seq: payload.head_seq,
        headSeq: payload.head_seq,
        minSeq:
          payload.min_seq !== undefined
            ? payload.min_seq
            : generationChanged
              ? 0
              : this.cursorMeta.minSeq,
        bootstrapEpoch: this.cursorMeta.bootstrapEpoch + 1,
      },
      false,
    );

    this.reconcileOptimisticSeq(
      payload.head_seq,
      payload.generation,
      { settleOtherGenerations: true },
      true,
    );
    this.syncIndices(true);
    this.refreshAllTopicTones();
    this.flush();
  }

  applyHelloOk(frame: Extract<WsServerFrame, { t: 'hello_ok' }>): void {
    // 已完成 bootstrap 且代际不一致时等待 resync bootstrap 切换，避免把旧 seq 挂在新 generation 上
    if (
      this.connMeta.bootstrapped &&
      this.cursorMeta.generation &&
      frame.generation !== this.cursorMeta.generation
    ) {
      return;
    }
    this.updateMetaSlices(
      undefined,
      {
        generation: frame.generation,
        headSeq: frame.head_seq,
        minSeq: frame.min_seq,
      },
      false,
    );
    this.reconcileOptimisticSeq(
      this.cursorMeta.seq,
      frame.generation,
      this.connMeta.connState === 'live' ? { maxAckAgeMs: this.ackFallbackMs } : undefined,
    );
  }

  applyDelta(frame: Extract<WsServerFrame, { t: 'delta' }>): boolean {
    if (!frame || typeof frame.entity !== 'string' || !Object.hasOwn(this.tables, frame.entity)) {
      return false;
    }
    if (this.cursorMeta.generation && frame.generation !== this.cursorMeta.generation) {
      return false;
    }
    if (typeof frame.seq !== 'number' || !Number.isFinite(frame.seq) || frame.seq <= this.cursorMeta.seq) {
      return false;
    }

    const table = this.tables[frame.entity] as unknown as Map<string, Record<string, unknown>>;
    const canonicalId = this.resolveCanonicalId(frame.entity, frame.id, frame.patch);
    const existing = table.get(canonicalId);
    const tombKey = `${frame.entity}:${canonicalId}`;
    const tombRev = this.tombstones.get(tombKey) ?? -1;

    const advanceCursor = (): void => {
      this.updateMetaSlices(
        undefined,
        {
          generation: frame.generation,
          seq: frame.seq,
          headSeq: Math.max(this.cursorMeta.headSeq, frame.seq),
        },
        false,
      );
      this.reconcileOptimisticSeq(frame.seq, frame.generation);
    };

    if (typeof frame.rev !== 'number' || !Number.isFinite(frame.rev)) {
      advanceCursor();
      return false;
    }

    if (frame.op === 'delete') {
      const existingRev = typeof existing?.rev === 'number' ? existing.rev : -1;
      const minAcceptableRev = Math.max(existingRev, tombRev);
      if (frame.rev < minAcceptableRev) {
        advanceCursor();
        return false;
      }
      this.tombstones.set(tombKey, Math.max(minAcceptableRev, frame.rev));
      if (existing) {
        table.delete(canonicalId);
        if (frame.entity === 'turn' && typeof existing.job_key === 'string' && existing.job_key) {
          const jk = existing.job_key;
          if (this.turnLive.delete(jk)) this.markDirty(`turnLive:${jk}`);
          if (this.turnSteps.delete(jk)) this.markDirty(`turnSteps:${jk}`);
        }
        this.bumpEntityVersion(frame.entity, canonicalId);
        this.recomputeIndexIfNeeded(frame.entity, canonicalId, existing, undefined);
      }
      advanceCursor();
      return true;
    }

    const existingRev = typeof existing?.rev === 'number' ? existing.rev : -1;
    if ((existing && frame.rev < existingRev) || (tombRev >= 0 && frame.rev <= tombRev)) {
      advanceCursor();
      return false;
    }
    if (tombRev >= 0 && frame.rev > tombRev) {
      this.tombstones.delete(tombKey);
    }

    const nextRecord = buildUpsertedRecord(
      frame.entity,
      canonicalId,
      frame.id,
      frame.rev,
      existing,
      frame.patch,
    );
    if (frame.entity === 'topic_desk' && frame.id !== canonicalId) {
      this.topicDeskAliases.set(frame.id, canonicalId);
    }
    table.set(canonicalId, nextRecord);
    if (frame.entity === 'timer' && !this.timersSupported) {
      this.timersSupported = true;
      this.markDirty('index:timersSupported');
    }
    this.bumpEntityVersion(frame.entity, canonicalId);
    this.recomputeIndexIfNeeded(frame.entity, canonicalId, existing, nextRecord);
    advanceCursor();
    return true;
  }

  applyTurnLive(frame: Extract<WsServerFrame, { t: 'turn_live' }>): void {
    const entry: TurnLiveEntry = {
      topic_id: frame.topic_id,
      job_key: frame.job_key,
      track: frame.track,
      live_state: frame.live_state as unknown as TurnLiveEntry['live_state'],
      updated_at: Date.now(),
    };
    this.turnLive.set(frame.job_key, entry);
    this.markDirty(`turnLive:${frame.job_key}`);
  }

  applyTurnStep(frame: Extract<WsServerFrame, { t: 'turn_step' }>): void {
    const prev = this.turnSteps.get(frame.job_key) ?? EMPTY_STEPS;
    const step: TurnStepEntity = {
      job_key: frame.job_key,
      step_seq: frame.step_seq,
      kind: frame.kind,
      status: frame.status,
      payload: frame.payload,
      ...(frame.ts !== undefined ? { ts: frame.ts } : {}),
    };
    const idx = prev.findIndex((item) => item.step_seq === frame.step_seq);
    let next: TurnStepEntity[];
    if (idx >= 0) {
      next = prev.slice();
      next[idx] = step;
    } else if (prev.length === 0 || prev[prev.length - 1].step_seq < frame.step_seq) {
      next = [...prev, step];
    } else {
      next = [...prev, step].sort((a, b) => a.step_seq - b.step_seq);
    }
    this.turnSteps.set(frame.job_key, Object.freeze(next));
    this.markDirty(`turnSteps:${frame.job_key}`);
  }

  /** 批量写入任务执行步骤（replace 用于打开话题或重连后 after_seq=0 整批覆盖；merge 用于增量合并），仅触发 1 次订阅通知。 */
  setTurnSteps(
    jobKey: string,
    steps: readonly TurnStepEntity[],
    mode: 'replace' | 'merge' = 'replace',
  ): void {
    if (!jobKey) return;
    const bySeq = new Map<number, TurnStepEntity>();
    if (mode === 'merge') {
      for (const prev of this.turnSteps.get(jobKey) ?? EMPTY_STEPS) {
        bySeq.set(prev.step_seq, prev);
      }
    }
    for (const item of steps) {
      if (typeof item.step_seq !== 'number' || !Number.isFinite(item.step_seq)) continue;
      bySeq.set(item.step_seq, { ...item, job_key: jobKey });
    }
    const sorted = Array.from(bySeq.values()).sort((a, b) => a.step_seq - b.step_seq);
    this.turnSteps.set(jobKey, Object.freeze(sorted));
    this.markDirtyImmediate(`turnSteps:${jobKey}`);
  }

  /** 更新主进程（Bridge）在线与副本同步健康状态，独立分桶广播，绝不唤醒业务实体订阅者。 */
  applyBridge(frame: Extract<WsServerFrame, { t: 'bridge' }>): void {
    this.bridgeMeta = {
      bridge: {
        online: Boolean(frame.online),
        at: typeof frame.at === 'number' && Number.isFinite(frame.at) ? frame.at : null,
        version: frame.version ?? null,
        copy_ok_at:
          typeof frame.copy_ok_at === 'number' && Number.isFinite(frame.copy_ok_at)
            ? frame.copy_ok_at
            : null,
        reconcile_ok_at:
          typeof frame.reconcile_ok_at === 'number' && Number.isFinite(frame.reconcile_ok_at)
            ? frame.reconcile_ok_at
            : null,
        reconcile_ms:
          typeof frame.reconcile_ms === 'number' && Number.isFinite(frame.reconcile_ms)
            ? frame.reconcile_ms
            : null,
        reconcile_degraded: Boolean(frame.reconcile_degraded),
      },
      receivedAt: Date.now(),
    };
    this.markDirtyImmediate('bridge');
  }

  /** 按需写入来自 REST 读接口的实体（如 GET /topics/:id/turns 返回的 turns/checkpoints/questions），不推进 WS seq。 */
  hydrateTopicBundle(bundle: {
    topics?: readonly TopicEntity[];
    turns?: readonly TurnEntity[];
    checkpoints?: readonly CheckpointEntity[];
    questions?: readonly QuestionEntity[];
    pageOps?: readonly PageOpEntity[];
  }): void {
    const touchedTopicIds = new Set<string>();
    let topicsChanged = false;
    let turnsChanged = false;
    let questionsChanged = false;
    let pageOpsChanged = false;

    const mergeItem = <K extends WsEntityType>(type: K, item: EntityRecordMap[K]): boolean => {
      const id = item.id;
      if (!id) return false;
      const tombRev = this.tombstones.get(`${type}:${id}`) ?? -1;
      const rev = typeof item.rev === 'number' && Number.isFinite(item.rev) ? item.rev : 0;
      if (tombRev >= 0 && rev <= tombRev) return false;
      const table = this.tables[type];
      const existing = table.get(id);
      if (existing && typeof existing.rev === 'number' && rev < existing.rev) {
        return false;
      }
      const next = existing ? ({ ...existing, ...item } as EntityRecordMap[K]) : item;
      table.set(id, next);
      this.bumpEntityVersion(type, id);
      return true;
    };

    for (const topic of bundle.topics ?? []) {
      if (mergeItem('topic', topic)) {
        topicsChanged = true;
        touchedTopicIds.add(topic.id);
      }
    }
    for (const turn of bundle.turns ?? []) {
      if (mergeItem('turn', turn)) {
        turnsChanged = true;
        if (turn.topic_id) touchedTopicIds.add(turn.topic_id);
      }
      if (turn.checkpoint && turn.checkpoint.id) {
        mergeItem('checkpoint', turn.checkpoint);
      }
    }
    for (const cp of bundle.checkpoints ?? []) {
      mergeItem('checkpoint', cp);
    }
    for (const q of bundle.questions ?? []) {
      if (mergeItem('question', q)) {
        questionsChanged = true;
        if (q.topic_id) touchedTopicIds.add(q.topic_id);
      }
    }
    for (const op of bundle.pageOps ?? []) {
      if (mergeItem('page_op', op)) {
        pageOpsChanged = true;
      }
    }

    if (topicsChanged) this.syncTopicIndices(false);
    if (turnsChanged) this.syncTurnIndices(false);
    if (questionsChanged) this.syncQuestionIndices(false);
    if (pageOpsChanged) this.syncPageOpIndices(false);
    for (const tid of touchedTopicIds) {
      this.refreshTopicTone(tid);
    }
    this.flush();
  }

  /** 将 POST /api/v1/ops 返回的收件实体即时写入 page_op 表，不推进 WS seq。 */
  upsertPageOp(op: PageOpEntity): void {
    this.hydrateTopicBundle({ pageOps: [op] });
  }

  // ── 轻量化乐观操作桥接 ───────────────────────────────────────────────────

  enqueueOp(
    req: HubOpRequest,
    options?: { opId?: string; patch?: OptimisticPatch },
  ): InflightOpRecord {
    const { record, affectedKey } = this.optimistic.enqueue(req, options);
    this.markDirty('inflight');
    if (affectedKey) {
      this.overlayCache.delete(affectedKey);
      this.markDirty(`entity:${affectedKey}`);
    }
    if (isStructuralPatch(record.patch)) {
      this.syncTopicIndices(false);
    }
    this.flush();
    return record;
  }

  markOpRetrying(opId: string): InflightOpRecord | null {
    const { record, affectedKey } = this.optimistic.markRetrying(opId);
    if (!record) return null;
    this.markDirty('inflight');
    if (affectedKey) {
      this.overlayCache.delete(affectedKey);
      this.markDirty(`entity:${affectedKey}`);
    }
    if (isStructuralPatch(record.patch)) {
      this.syncTopicIndices(false);
    }
    this.flush();
    return record;
  }

  acknowledgeOp(opId: string, response: HubOpResponse): void {
    const prevPatch = this.optimistic.get(opId)?.patch;
    const { settled, affectedKey } = this.optimistic.acknowledge(
      opId,
      response,
      this.cursorMeta.seq,
      this.cursorMeta.generation,
    );
    this.markDirty('inflight');
    if (affectedKey) {
      this.overlayCache.delete(affectedKey);
      this.markDirty(`entity:${affectedKey}`);
    }
    if (settled && isStructuralPatch(prevPatch)) {
      this.syncTopicIndices(false);
    }
    this.refreshAckFallbackTimer();
    this.flush();
  }

  failOp(opId: string, error: HubApiError): void {
    const prevPatch = this.optimistic.get(opId)?.patch;
    const { affectedKey } = this.optimistic.fail(opId, error);
    this.markDirty('inflight');
    if (affectedKey) {
      this.overlayCache.delete(affectedKey);
      this.markDirty(`entity:${affectedKey}`);
    }
    if (isStructuralPatch(prevPatch)) {
      this.syncTopicIndices(false);
    }
    this.refreshAckFallbackTimer();
    this.flush();
  }

  dismissOp(opId: string): void {
    const prevPatch = this.optimistic.get(opId)?.patch;
    const { dismissed, affectedKey } = this.optimistic.dismiss(opId);
    if (!dismissed) return;
    this.markDirty('inflight');
    if (affectedKey) {
      this.overlayCache.delete(affectedKey);
      this.markDirty(`entity:${affectedKey}`);
    }
    if (isStructuralPatch(prevPatch)) {
      this.syncTopicIndices(false);
    }
    this.refreshAckFallbackTimer();
    this.flush();
  }

  dismissFailedOps(): number {
    const { dismissed, affectedKeys } = this.optimistic.dismissFailed();
    if (dismissed === 0) return 0;
    this.markDirty('inflight');
    let touchTopicIdx = false;
    for (const key of affectedKeys) {
      this.overlayCache.delete(key);
      this.markDirty(`entity:${key}`);
      if (key.startsWith('topic:') || key.startsWith('topic_desk:')) touchTopicIdx = true;
    }
    if (touchTopicIdx) this.syncTopicIndices(false);
    this.flush();
    return dismissed;
  }

  clearOps(): void {
    if (this.optimistic.getAll().length === 0) {
      if (this.ackFallbackTimer !== null) {
        clearTimeout(this.ackFallbackTimer);
        this.ackFallbackTimer = null;
      }
      return;
    }
    const affected = this.optimistic.clear();
    if (this.ackFallbackTimer !== null) {
      clearTimeout(this.ackFallbackTimer);
      this.ackFallbackTimer = null;
    }
    this.markDirty('inflight');
    let touchTopicIdx = false;
    for (const key of affected) {
      this.overlayCache.delete(key);
      this.markDirty(`entity:${key}`);
      if (key.startsWith('topic:') || key.startsWith('topic_desk:')) touchTopicIdx = true;
    }
    if (touchTopicIdx) this.syncTopicIndices(false);
    this.flush();
  }

  settleExpiredOps(maxAgeMs: number = this.ackFallbackMs, now?: number): number {
    const settled = this.reconcileOptimisticSeq(this.cursorMeta.seq, this.cursorMeta.generation, {
      maxAckAgeMs: maxAgeMs,
      now,
    });
    if (settled > 0) this.flush();
    return settled;
  }

  private refreshAckFallbackTimer(): void {
    if (this.ackFallbackTimer !== null) {
      clearTimeout(this.ackFallbackTimer);
      this.ackFallbackTimer = null;
    }
    // 仅在实时连接处于 live 且开启兜底阈值时，按同代最早未到期 acked 操作重排定时器。
    if (this.connMeta.connState !== 'live' || this.ackFallbackMs <= 0) return;
    const delayMs = this.optimistic.getNextAckExpiryMs(
      this.ackFallbackMs,
      this.cursorMeta.generation,
    );
    if (delayMs === null) return;
    const timer = setTimeout(() => {
      this.ackFallbackTimer = null;
      if (this.connMeta.connState !== 'live') return;
      this.settleExpiredOps(this.ackFallbackMs);
      this.refreshAckFallbackTimer();
    }, Math.max(1, delayMs));
    if (
      typeof timer === 'object' &&
      timer !== null &&
      'unref' in timer &&
      typeof timer.unref === 'function'
    ) {
      timer.unref();
    }
    this.ackFallbackTimer = timer;
  }

  private reconcileOptimisticSeq(
    seq: number,
    generation?: string,
    opts?: ReconcileOptions,
    skipIndexSync = false,
  ): number {
    const { settled, affectedKeys } = this.optimistic.reconcileSeq(seq, generation, opts);
    if (settled === 0) {
      this.refreshAckFallbackTimer();
      return 0;
    }
    this.markDirty('inflight');
    let touchTopicIdx = false;
    for (const key of affectedKeys) {
      this.overlayCache.delete(key);
      this.markDirty(`entity:${key}`);
      if (key.startsWith('topic:') || key.startsWith('topic_desk:')) {
        touchTopicIdx = true;
      }
    }
    if (touchTopicIdx && !skipIndexSync) {
      this.syncTopicIndices(false);
    }
    this.refreshAckFallbackTimer();
    return settled;
  }

  // ── 全局右侧唯一单槽（rightRail） ─────────────────────────────────────────

  openRightRail(
    slot: Exclude<RightRailSlot, null>,
    targetId: string,
    opts?: { splitMode?: boolean; title?: string; meta?: Record<string, unknown> },
  ): void {
    const splitMode = opts?.splitMode ?? false;
    this.rightRail = Object.freeze({
      slot,
      targetId,
      splitMode,
      title: opts?.title,
      meta: opts?.meta,
    });
    this.markDirtyImmediate('rightRail');
  }

  setRightRailSplitMode(splitMode: boolean): void {
    if (this.rightRail.slot === null || this.rightRail.splitMode === splitMode) return;
    this.rightRail = Object.freeze({ ...this.rightRail, splitMode });
    this.markDirtyImmediate('rightRail');
  }

  /** Esc 语义：仅关闭浮层抽屉（含 768–1023px 窄桌面降级浮层态），不误关宽屏并排对照。 */
  closeRightRailOverlay(effectiveSplit?: boolean): boolean {
    const isSplit = effectiveSplit ?? this.rightRail.splitMode;
    if (this.rightRail.slot === null || isSplit) return false;
    this.rightRail = EMPTY_RIGHT_RAIL;
    this.markDirtyImmediate('rightRail');
    return true;
  }

  closeRightRail(): void {
    if (this.rightRail.slot === null) return;
    this.rightRail = EMPTY_RIGHT_RAIL;
    this.markDirtyImmediate('rightRail');
  }

  // ── 壳层 UI 状态（主题、工作标签栏、命令面板、侧栏展开） ──────────────────

  setTheme(theme: ThemeMode): void {
    if (this.ui.theme === theme && this.ui.themePreference === theme) return;
    this.ui = { ...this.ui, theme, themePreference: theme };
    this.markDirtyImmediate('ui');
  }

  setThemePreference(themePreference: ThemePreference, resolvedTheme: ThemeMode): void {
    if (this.ui.themePreference === themePreference && this.ui.theme === resolvedTheme) return;
    this.ui = { ...this.ui, themePreference, theme: resolvedTheme };
    this.markDirtyImmediate('ui');
  }

  setDensity(density: DensityMode): void {
    if (this.ui.density === density) return;
    this.ui = { ...this.ui, density };
    this.markDirtyImmediate('ui');
  }

  setMobileSidebarOpen(open: boolean): void {
    if (this.ui.mobileSidebarOpen === open) return;
    this.ui = { ...this.ui, mobileSidebarOpen: open };
    this.markDirtyImmediate('ui');
  }

  setCommandPaletteOpen(open: boolean): void {
    if (this.ui.commandPaletteOpen === open) return;
    this.ui = { ...this.ui, commandPaletteOpen: open };
    this.markDirtyImmediate('ui');
  }

  toggleProjectExpanded(projectId: string): void {
    const prev = Boolean(this.ui.expandedProjects[projectId]);
    this.ui = {
      ...this.ui,
      expandedProjects: { ...this.ui.expandedProjects, [projectId]: !prev },
    };
    this.markDirtyImmediate('ui');
  }

  syncActiveTabForPath(pathname: string): void {
    const hit = this.ui.tabs.find((item) => item.path === pathname);
    const nextActiveId = hit ? hit.id : null;
    if (this.ui.activeTabId === nextActiveId) return;
    this.ui = { ...this.ui, activeTabId: nextActiveId };
    this.markDirtyImmediate('ui');
  }

  openWorkTab(tab: WorkTab): void {
    const existing = this.ui.tabs.find((item) => item.id === tab.id);
    let nextTabs: WorkTab[];
    if (existing) {
      nextTabs = this.ui.tabs.map((item) =>
        item.id === tab.id
          ? { ...item, ...tab, preview: item.preview && tab.preview }
          : item,
      );
    } else if (tab.preview) {
      const previewIdx = this.ui.tabs.findIndex((item) => item.preview);
      if (previewIdx >= 0) {
        nextTabs = this.ui.tabs.slice();
        nextTabs[previewIdx] = tab;
      } else {
        nextTabs = [...this.ui.tabs, tab];
      }
    } else {
      nextTabs = [...this.ui.tabs, tab];
    }

    while (nextTabs.length > MAX_WORK_TABS) {
      const evictIdx = nextTabs.findIndex((item) => item.id !== 'cockpit' && item.id !== tab.id);
      if (evictIdx < 0) break;
      nextTabs.splice(evictIdx, 1);
    }

    this.ui = {
      ...this.ui,
      tabs: Object.freeze(nextTabs),
      activeTabId: tab.id,
    };
    this.markDirtyImmediate('ui');
  }

  promoteWorkTab(tabId: string): void {
    const hit = this.ui.tabs.find((item) => item.id === tabId);
    if (!hit || !hit.preview) return;
    this.ui = {
      ...this.ui,
      tabs: Object.freeze(
        this.ui.tabs.map((item) => (item.id === tabId ? { ...item, preview: false } : item)),
      ),
    };
    this.markDirtyImmediate('ui');
  }

  closeWorkTab(tabId: string): string | null {
    if (tabId === 'cockpit') return this.ui.activeTabId;
    const idx = this.ui.tabs.findIndex((item) => item.id === tabId);
    if (idx < 0) return this.ui.activeTabId;
    const nextTabs = this.ui.tabs.filter((item) => item.id !== tabId);
    const nextActive =
      this.ui.activeTabId === tabId
        ? (nextTabs[Math.max(0, idx - 1)]?.id ?? 'cockpit')
        : this.ui.activeTabId;
    this.ui = {
      ...this.ui,
      tabs: Object.freeze(nextTabs),
      activeTabId: nextActive,
    };
    this.markDirtyImmediate('ui');
    return nextActive;
  }

  // ── 内部版本与分域精准增量索引维护（未变更数组保持 Object.is 引用稳定） ───

  private resolveCanonicalId(
    entity: WsEntityType,
    frameId: string,
    patch?: Record<string, unknown>,
  ): string {
    if (entity !== 'topic_desk') return frameId;
    if (typeof patch?.topic_id === 'string' && patch.topic_id) return patch.topic_id;
    return this.topicDeskAliases.get(frameId) ?? frameId;
  }

  private bumpEntityVersion(entity: WsEntityType, id: string): void {
    const key = `${entity}:${id}`;
    this.entityVersions.set(key, (this.entityVersions.get(key) ?? 0) + 1);
    this.overlayCache.delete(key);
    this.markDirty(`entity:${key}`);
  }

  private resolveOverlaidTopic = (raw: TopicEntity): TopicEntity => {
    return this.getEntity('topic', raw.id) ?? raw;
  };

  private resolveOverlaidDesk = (topicId: string): TopicDeskEntity | undefined => {
    return this.getEntity('topic_desk', topicId);
  };

  private recomputeIndexIfNeeded(
    entity: WsEntityType,
    id: string,
    prev: Record<string, unknown> | undefined,
    next: Record<string, unknown> | undefined,
  ): void {
    if (entity === 'topic') {
      const structural =
        !prev ||
        !next ||
        prev.number !== next.number ||
        prev.project_id !== next.project_id ||
        prev.custody !== next.custody ||
        prev.pinned_at !== next.pinned_at ||
        prev.dismissed !== next.dismissed;
      if (structural) {
        this.syncTopicIndices(false);
      } else if (prev.updated_at !== next.updated_at) {
        this.repositionUpdatedTopic(id, typeof next.project_id === 'string' ? next.project_id : null);
      }
      if (!prev || !next || prev.tone !== next.tone) {
        this.refreshTopicTone(id);
      }
      return;
    }

    if (entity === 'topic_desk') {
      const structural =
        !prev ||
        !next ||
        prev.topic_id !== next.topic_id ||
        prev.in_desk !== next.in_desk ||
        prev.closed !== next.closed;
      if (structural) this.syncTopicIndices(false);
      return;
    }

    if (entity === 'project') {
      const structural =
        !prev ||
        !next ||
        prev.pending_count !== next.pending_count ||
        prev.updated_at !== next.updated_at;
      if (structural) this.syncProjectIndices(false);
      return;
    }

    if (entity === 'account') {
      const structural =
        !prev ||
        !next ||
        prev.harness !== next.harness ||
        prev.provider !== next.provider;
      if (structural) this.syncAccountIndices(false);
      return;
    }

    if (entity === 'timer') {
      const structural =
        !prev ||
        !next ||
        prev.kind !== next.kind ||
        prev.next_at !== next.next_at ||
        prev.status !== next.status;
      if (structural) this.syncTimerIndices(false);
      return;
    }

    if (entity === 'turn') {
      const structural =
        !prev ||
        !next ||
        prev.topic_id !== next.topic_id ||
        prev.status !== next.status ||
        prev.started_at !== next.started_at ||
        prev.created_at !== next.created_at ||
        prev.merged_into_job_id !== next.merged_into_job_id ||
        prev.never_started !== next.never_started;
      if (structural) this.syncTurnIndices(false);
      const prevTid = typeof prev?.topic_id === 'string' ? prev.topic_id : '';
      const nextTid = typeof next?.topic_id === 'string' ? next.topic_id : '';
      if (prevTid) this.refreshTopicTone(prevTid);
      if (nextTid && nextTid !== prevTid) this.refreshTopicTone(nextTid);
      return;
    }

    if (entity === 'question') {
      const structural =
        !prev ||
        !next ||
        prev.topic_id !== next.topic_id ||
        prev.status !== next.status ||
        prev.created_at !== next.created_at;
      if (structural) this.syncQuestionIndices(false);
      const prevTid = typeof prev?.topic_id === 'string' ? prev.topic_id : '';
      const nextTid = typeof next?.topic_id === 'string' ? next.topic_id : '';
      if (prevTid) this.refreshTopicTone(prevTid);
      if (nextTid && nextTid !== prevTid) this.refreshTopicTone(nextTid);
      return;
    }

    if (entity === 'page_op') {
      const structural =
        !prev ||
        !next ||
        prev.topic_id !== next.topic_id ||
        prev.n !== next.n ||
        prev.created_at !== next.created_at;
      if (structural) this.syncPageOpIndices(false);
    }
  }

  private repositionUpdatedTopic(topicId: string, projectId: string | null): void {
    const prev = this.indices;
    const getTopic = (id: string): TopicEntity | undefined => this.getEntity('topic', id);
    const nextAll = repositionTopicId(prev.allTopicIds, topicId, getTopic);
    // 位置与相邻元素顺序不变时，所有派生有序子列均不变，直接 O(1) 返回
    if (nextAll === prev.allTopicIds) return;

    const nextDesk = repositionTopicId(prev.deskTopicIds, topicId, getTopic);
    const nextPinned = repositionTopicId(prev.pinnedTopicIds, topicId, getTopic);
    let nextProjectTopicIds = prev.projectTopicIds;

    if (projectId) {
      const curBucket = prev.projectTopicIds.get(projectId);
      if (curBucket) {
        const nextBucket = repositionTopicId(curBucket, topicId, getTopic);
        if (nextBucket !== curBucket) {
          const cloned = new Map(prev.projectTopicIds);
          cloned.set(projectId, nextBucket);
          nextProjectTopicIds = cloned;
          this.markDirty(`index:projectTopics:${projectId}`);
        }
      }
    }

    let nextByNumber = prev.byNumber;
    const moved = getTopic(topicId);
    if (moved && typeof moved.number === 'number' && Number.isFinite(moved.number) && moved.number >= 1) {
      const num = Math.trunc(moved.number);
      const prevWinner = prev.byNumber.get(num);
      if (prevWinner && prevWinner !== topicId) {
        const movedPos = nextAll.indexOf(topicId);
        const winnerPos = nextAll.indexOf(prevWinner);
        if (movedPos >= 0 && (winnerPos < 0 || movedPos < winnerPos)) {
          const clonedMap = new Map(prev.byNumber);
          clonedMap.set(num, topicId);
          nextByNumber = clonedMap;
          this.markDirty('index:byNumber');
        }
      }
    }

    this.indices = {
      ...prev,
      byNumber: nextByNumber,
      allTopicIds: nextAll,
      deskTopicIds: nextDesk,
      pinnedTopicIds: nextPinned,
      projectTopicIds: nextProjectTopicIds,
    };
    this.markDirty('index:topics');
    if (nextDesk !== prev.deskTopicIds) this.markDirty('index:desk');
    if (nextPinned !== prev.pinnedTopicIds) this.markDirty('index:pinned');
  }

  private syncTopicIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const hasTopicOverlay = this.optimistic.hasActiveEntityOverlay('topic');
    const hasDeskOverlay = this.optimistic.hasActiveEntityOverlay('topic_desk');
    const next = buildTopicIndices(this.tables.topic, this.tables.topic_desk, {
      resolveTopic: hasTopicOverlay ? this.resolveOverlaidTopic : undefined,
      resolveDesk: hasDeskOverlay ? this.resolveOverlaidDesk : undefined,
    });

    const deskChanged = !sameStringArray(prev.deskTopicIds, next.deskTopicIds);
    const pinnedChanged = !sameStringArray(prev.pinnedTopicIds, next.pinnedTopicIds);
    const allChanged = !sameStringArray(prev.allTopicIds, next.allTopicIds);

    const mergedProjectTopicIds = new Map<string, readonly string[]>();
    const projectKeys = new Set([...prev.projectTopicIds.keys(), ...next.projectTopicIds.keys()]);
    for (const pid of projectKeys) {
      const prevArr = prev.projectTopicIds.get(pid);
      const nextArr = next.projectTopicIds.get(pid);
      if (nextArr) {
        if (prevArr && sameStringArray(prevArr, nextArr)) {
          mergedProjectTopicIds.set(pid, prevArr);
        } else {
          mergedProjectTopicIds.set(pid, nextArr);
          this.markDirty(`index:projectTopics:${pid}`);
        }
      } else if (prevArr) {
        this.markDirty(`index:projectTopics:${pid}`);
      }
      if (forceNotifyAll) {
        this.markDirty(`index:projectTopics:${pid}`);
      }
    }

    let byNumberChanged = prev.byNumber.size !== next.byNumber.size;
    if (!byNumberChanged) {
      for (const [num, id] of next.byNumber.entries()) {
        if (prev.byNumber.get(num) !== id) {
          byNumberChanged = true;
          break;
        }
      }
    }

    this.indices = {
      ...prev,
      byNumber: byNumberChanged ? next.byNumber : prev.byNumber,
      deskTopicIds: deskChanged ? next.deskTopicIds : prev.deskTopicIds,
      pinnedTopicIds: pinnedChanged ? next.pinnedTopicIds : prev.pinnedTopicIds,
      allTopicIds: allChanged ? next.allTopicIds : prev.allTopicIds,
      projectTopicIds: mergedProjectTopicIds,
    };

    if (forceNotifyAll || deskChanged) this.markDirty('index:desk');
    if (forceNotifyAll || pinnedChanged) this.markDirty('index:pinned');
    if (forceNotifyAll || allChanged) this.markDirty('index:topics');
    if (forceNotifyAll || byNumberChanged) this.markDirty('index:byNumber');
  }

  private syncProjectIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { projectIds } = buildProjectIndices(this.tables.project);
    const changed = !sameStringArray(prev.projectIds, projectIds);
    if (changed) {
      this.indices = { ...prev, projectIds };
    }
    if (forceNotifyAll || changed) this.markDirty('index:projects');
  }

  private syncTurnIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { topicTurnIds, activeRunIds } = buildTurnIndices(this.tables.turn);
    const runsChanged = !sameStringArray(prev.activeRunIds, activeRunIds);

    const mergedTopicTurnIds = new Map<string, readonly string[]>();
    const turnKeys = new Set([...prev.topicTurnIds.keys(), ...topicTurnIds.keys()]);
    for (const tid of turnKeys) {
      const prevArr = prev.topicTurnIds.get(tid);
      const nextArr = topicTurnIds.get(tid);
      if (nextArr) {
        if (prevArr && sameStringArray(prevArr, nextArr)) {
          mergedTopicTurnIds.set(tid, prevArr);
        } else {
          mergedTopicTurnIds.set(tid, nextArr);
          this.markDirty(`index:topicTurns:${tid}`);
        }
      } else if (prevArr) {
        this.markDirty(`index:topicTurns:${tid}`);
      }
      if (forceNotifyAll) {
        this.markDirty(`index:topicTurns:${tid}`);
      }
    }

    this.indices = {
      ...prev,
      topicTurnIds: mergedTopicTurnIds,
      activeRunIds: runsChanged ? activeRunIds : prev.activeRunIds,
    };
    if (forceNotifyAll || runsChanged) this.markDirty('index:runs');
  }

  private syncQuestionIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { pendingQuestionIds, topicQuestionIds } = buildQuestionIndices(this.tables.question);
    const pendingChanged = !sameStringArray(prev.pendingQuestionIds, pendingQuestionIds);

    const mergedTopicQuestionIds = new Map<string, readonly string[]>();
    const qKeys = new Set([...prev.topicQuestionIds.keys(), ...topicQuestionIds.keys()]);
    for (const tid of qKeys) {
      const prevArr = prev.topicQuestionIds.get(tid);
      const nextArr = topicQuestionIds.get(tid);
      if (nextArr) {
        if (prevArr && sameStringArray(prevArr, nextArr)) {
          mergedTopicQuestionIds.set(tid, prevArr);
        } else {
          mergedTopicQuestionIds.set(tid, nextArr);
          this.markDirty(`index:topicQuestions:${tid}`);
        }
      } else if (prevArr) {
        this.markDirty(`index:topicQuestions:${tid}`);
      }
      if (forceNotifyAll) {
        this.markDirty(`index:topicQuestions:${tid}`);
      }
    }

    this.indices = {
      ...prev,
      pendingQuestionIds: pendingChanged ? pendingQuestionIds : prev.pendingQuestionIds,
      topicQuestionIds: mergedTopicQuestionIds,
    };
    if (forceNotifyAll || pendingChanged) this.markDirty('index:questions');
  }

  private syncPageOpIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { topicPageOpIds, allPageOpIds } = buildPageOpIndices(this.tables.page_op);
    const allChanged = !sameStringArray(prev.allPageOpIds, allPageOpIds);

    const mergedTopicPageOpIds = new Map<string, readonly string[]>();
    const keys = new Set([...prev.topicPageOpIds.keys(), ...topicPageOpIds.keys()]);
    for (const tid of keys) {
      const prevArr = prev.topicPageOpIds.get(tid);
      const nextArr = topicPageOpIds.get(tid);
      if (nextArr) {
        if (prevArr && sameStringArray(prevArr, nextArr)) {
          mergedTopicPageOpIds.set(tid, prevArr);
        } else {
          mergedTopicPageOpIds.set(tid, nextArr);
          this.markDirty(`index:topicPageOps:${tid}`);
        }
      } else if (prevArr) {
        this.markDirty(`index:topicPageOps:${tid}`);
      }
      if (forceNotifyAll) {
        this.markDirty(`index:topicPageOps:${tid}`);
      }
    }

    this.indices = {
      ...prev,
      topicPageOpIds: mergedTopicPageOpIds,
      allPageOpIds: allChanged ? allPageOpIds : prev.allPageOpIds,
    };
    if (forceNotifyAll || allChanged) this.markDirty('index:pageOps');
  }

  private computeTopicToneFromTables(topicId: string): ToneKey {
    const topic = this.tables.topic.get(topicId);
    const turnIds = this.indices.topicTurnIds.get(topicId) ?? EMPTY_IDS;
    const turns: TurnEntity[] = [];
    for (const id of turnIds) {
      const t = this.tables.turn.get(id);
      if (t) turns.push(t);
    }
    const qIds = this.indices.topicQuestionIds.get(topicId) ?? EMPTY_IDS;
    const questions: QuestionEntity[] = [];
    for (const id of qIds) {
      const q = this.tables.question.get(id);
      if (q) questions.push(q);
    }
    return computeTopicTone(turns, questions, topic?.tone);
  }

  private refreshTopicTone(topicId: string): void {
    if (!topicId) return;
    const prev = this.topicToneCache.get(topicId);
    const next = this.computeTopicToneFromTables(topicId);
    this.topicToneCache.set(topicId, next);
    if (prev !== next) {
      this.markDirty(`topicTone:${topicId}`);
    }
  }

  private refreshAllTopicTones(): void {
    const allIds = new Set<string>([
      ...this.topicToneCache.keys(),
      ...this.tables.topic.keys(),
      ...this.indices.topicTurnIds.keys(),
      ...this.indices.topicQuestionIds.keys(),
    ]);
    for (const tid of allIds) {
      this.refreshTopicTone(tid);
    }
  }

  private syncAccountIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { accountIds } = buildAccountIndices(this.tables.account);
    const changed = !sameStringArray(prev.accountIds, accountIds);
    this.indices = {
      ...prev,
      accountIds: changed ? accountIds : prev.accountIds,
    };
    if (forceNotifyAll || changed) this.markDirty('index:accounts');
  }

  private syncTimerIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const { timerIds } = buildTimerIndices(this.tables.timer);
    const changed = !sameStringArray(prev.timerIds, timerIds);
    this.indices = {
      ...prev,
      timerIds: changed ? timerIds : prev.timerIds,
    };
    if (forceNotifyAll || changed) this.markDirty('index:timers');
  }

  private syncIndices(forceNotifyAll: boolean): void {
    this.syncTopicIndices(forceNotifyAll);
    this.syncProjectIndices(forceNotifyAll);
    this.syncTurnIndices(forceNotifyAll);
    this.syncQuestionIndices(forceNotifyAll);
    this.syncPageOpIndices(forceNotifyAll);
    this.syncAccountIndices(forceNotifyAll);
    this.syncTimerIndices(forceNotifyAll);
  }
}
