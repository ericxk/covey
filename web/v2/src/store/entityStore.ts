/**
 * 单实例归一化 EntityStore：
 * - 按实体主键与频道分桶订阅，单实体更新仅通知对应 ID 监听者（O(1) 复杂度）；
 * - 同一帧内多笔 delta / turn_step 经 requestAnimationFrame 批合派发；
 * - 管理全局唯一 rightRail 单槽互斥状态、工作标签栏与轻量化 optimisticOps。
 */
import {
  WS_ENTITY_TYPES,
  type BootstrapPayload,
  type HubApiError,
  type HubOpRequest,
  type HubOpResponse,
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
} from './optimisticOps';
import { buildAllIndices, sameStringArray } from './reducer';
import {
  createInitialMeta,
  createInitialShellUi,
  EMPTY_RIGHT_RAIL,
  MAX_WORK_TABS,
  type EntityRecordMap,
  type RightRailSlot,
  type RightRailState,
  type ShellUiState,
  type StoreIndices,
  type StoreMeta,
  type ThemeMode,
  type TurnLiveEntry,
  type WorkTab,
} from './schema';

export type StoreListener = () => void;

const EMPTY_STEPS: readonly TurnStepEntity[] = Object.freeze([]);
const EMPTY_IDS: readonly string[] = Object.freeze([]);

type TableSet = { [K in WsEntityType]: Map<string, EntityRecordMap[K]> };

function createEmptyTables(): TableSet {
  return {
    topic: new Map(),
    topic_desk: new Map(),
    project: new Map(),
    turn: new Map(),
    question: new Map(),
    timer: new Map(),
    account: new Map(),
    memory: new Map(),
    plugin: new Map(),
  };
}

export class EntityStore implements OptimisticStoreTarget {
  private meta: StoreMeta = createInitialMeta();
  private tables: TableSet = createEmptyTables();
  private readonly entityVersions = new Map<string, number>();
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
  });
  private rightRail: RightRailState = EMPTY_RIGHT_RAIL;
  private ui: ShellUiState;
  private readonly optimistic = new OptimisticOpsManager();

  private readonly listeners = new Map<string, Set<StoreListener>>();
  private readonly dirtyKeys = new Set<string>();
  private flushScheduled = false;

  constructor(initialTheme: ThemeMode = 'light') {
    this.ui = createInitialShellUi(initialTheme);
  }

  // ── 精细频道订阅与 rAF 批合 ──────────────────────────────────────────────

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

  private markDirty(key: string): void {
    this.dirtyKeys.add(key);
    if (this.flushScheduled) return;
    this.flushScheduled = true;
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => this.flush());
    } else {
      queueMicrotask(() => this.flush());
    }
  }

  /** 立即冲刷当前所有脏频道（同一帧每个监听函数最多被唤醒一次）。 */
  flush(): void {
    this.flushScheduled = false;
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
      listener();
    }
  }

  // ── 快照读取器（全部保证未变更时引用稳定，供 useSyncExternalStore 直接使用） ──

  getMeta(): StoreMeta {
    return this.meta;
  }

  getSeq(): number {
    return this.meta.seq;
  }

  getEntityVersion(entity: WsEntityType, id: string): number {
    return this.entityVersions.get(`${entity}:${id}`) ?? 0;
  }

  getRawEntity<K extends WsEntityType>(entity: K, id: string): EntityRecordMap[K] | undefined {
    return this.tables[entity].get(id);
  }

  getEntity<K extends WsEntityType>(entity: K, id: string): EntityRecordMap[K] | undefined {
    const raw = this.tables[entity].get(id);
    if (!raw) return undefined;
    const overlayVer = this.optimistic.getEntityOverlayVersion(entity, id);
    if (overlayVer === 0) return raw;

    const cacheKey = `${entity}:${id}`;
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

  setConnState(
    connState: WsConnState,
    info?: { graceUntil?: number; attempts?: number; error?: string },
  ): void {
    const nextGrace = info?.graceUntil ?? this.meta.graceUntil;
    const nextAttempts = info?.attempts ?? this.meta.resyncAttempts;
    const nextError = info && 'error' in info ? info.error : this.meta.resyncError;
    if (
      this.meta.connState === connState &&
      this.meta.graceUntil === nextGrace &&
      this.meta.resyncAttempts === nextAttempts &&
      this.meta.resyncError === nextError
    ) {
      return;
    }
    this.meta = {
      ...this.meta,
      connState,
      graceUntil: nextGrace,
      resyncAttempts: nextAttempts,
      resyncError: nextError,
    };
    this.markDirty('meta');
  }

  applyBootstrap(payload: BootstrapPayload): void {
    const prevIds = new Map<WsEntityType, Set<string>>();
    for (const type of WS_ENTITY_TYPES) {
      prevIds.set(type, new Set(this.tables[type].keys()));
    }

    const nextTables = createEmptyTables();
    const put = <K extends WsEntityType>(type: K, list?: readonly EntityRecordMap[K][]): void => {
      if (!list) return;
      for (const item of list) {
        nextTables[type].set(item.id, item);
      }
    };

    put('topic', payload.desk_topics);
    put('topic_desk', payload.topic_desks);
    put('project', payload.projects_summary);
    put('question', payload.pending_questions);
    put('turn', payload.active_runs);
    put('timer', payload.timers);
    put('account', payload.accounts);
    put('memory', payload.memories);
    put('plugin', payload.plugins);

    this.tables = nextTables;
    this.overlayCache.clear();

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

    this.meta = {
      ...this.meta,
      generation: payload.generation,
      seq: payload.head_seq,
      headSeq: payload.head_seq,
      minSeq: payload.min_seq ?? this.meta.minSeq,
      hubRev: payload.hub_rev ?? this.meta.hubRev,
      bootstrapped: true,
    };
    this.markDirty('meta');

    this.reconcileOptimisticSeq(payload.head_seq);
    this.syncIndices(true);
  }

  applyHelloOk(frame: Extract<WsServerFrame, { t: 'hello_ok' }>): void {
    this.meta = {
      ...this.meta,
      generation: frame.generation,
      headSeq: frame.head_seq,
      minSeq: frame.min_seq,
    };
    this.markDirty('meta');
  }

  applyDelta(frame: Extract<WsServerFrame, { t: 'delta' }>): boolean {
    if (this.meta.generation && frame.generation !== this.meta.generation) {
      return false;
    }
    if (frame.seq <= this.meta.seq) {
      return false;
    }

    const table = this.tables[frame.entity] as unknown as Map<string, Record<string, unknown>>;
    const existing = table.get(frame.id);

    if (frame.op === 'delete') {
      if (existing) {
        table.delete(frame.id);
        this.bumpEntityVersion(frame.entity, frame.id);
        this.recomputeIndexIfNeeded(frame.entity, existing, undefined);
      }
    } else {
      const prevRev = typeof existing?.rev === 'number' ? existing.rev : -1;
      if (existing && frame.rev < prevRev) {
        return false;
      }
      const nextRecord = existing
        ? { ...existing, ...frame.patch, id: frame.id, rev: frame.rev }
        : { id: frame.id, rev: frame.rev, ...frame.patch };
      table.set(frame.id, nextRecord);
      this.bumpEntityVersion(frame.entity, frame.id);
      this.recomputeIndexIfNeeded(frame.entity, existing, nextRecord);
    }

    this.meta = {
      ...this.meta,
      generation: frame.generation,
      seq: frame.seq,
      headSeq: Math.max(this.meta.headSeq, frame.seq),
    };
    this.markDirty('meta');
    this.reconcileOptimisticSeq(frame.seq);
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

  // ── 轻量化乐观操作桥接 ───────────────────────────────────────────────────

  enqueueOp(
    req: HubOpRequest,
    options?: { opId?: string; patch?: OptimisticPatch },
  ): InflightOpRecord {
    const { record, affectedKey } = this.optimistic.enqueue(req, options);
    this.markDirty('inflight');
    if (affectedKey) this.markDirty(`entity:${affectedKey}`);
    return record;
  }

  markOpRetrying(opId: string): InflightOpRecord | null {
    const { record, affectedKey } = this.optimistic.markRetrying(opId);
    if (record) this.markDirty('inflight');
    if (affectedKey) this.markDirty(`entity:${affectedKey}`);
    return record;
  }

  acknowledgeOp(opId: string, response: HubOpResponse): void {
    const { affectedKey } = this.optimistic.acknowledge(opId, response, this.meta.seq);
    this.markDirty('inflight');
    if (affectedKey) this.markDirty(`entity:${affectedKey}`);
  }

  failOp(opId: string, error: HubApiError): void {
    const { affectedKey } = this.optimistic.fail(opId, error);
    this.markDirty('inflight');
    if (affectedKey) this.markDirty(`entity:${affectedKey}`);
  }

  dismissOp(opId: string): void {
    const { affectedKey } = this.optimistic.dismiss(opId);
    this.markDirty('inflight');
    if (affectedKey) this.markDirty(`entity:${affectedKey}`);
  }

  private reconcileOptimisticSeq(seq: number): void {
    const affected = this.optimistic.reconcileSeq(seq);
    if (affected.length === 0) return;
    this.markDirty('inflight');
    for (const key of affected) {
      this.markDirty(`entity:${key}`);
    }
  }

  // ── 全局右侧唯一单槽（rightRail） ─────────────────────────────────────────

  openRightRail(
    slot: Exclude<RightRailSlot, null>,
    targetId: string,
    opts?: { splitMode?: boolean; title?: string; meta?: Record<string, unknown> },
  ): void {
    const splitMode = opts?.splitMode ?? this.rightRail.splitMode;
    this.rightRail = Object.freeze({
      slot,
      targetId,
      splitMode,
      title: opts?.title,
      meta: opts?.meta,
    });
    this.markDirty('rightRail');
  }

  setRightRailSplitMode(splitMode: boolean): void {
    if (this.rightRail.slot === null || this.rightRail.splitMode === splitMode) return;
    this.rightRail = Object.freeze({ ...this.rightRail, splitMode });
    this.markDirty('rightRail');
  }

  /** Esc 语义：仅关闭浮层抽屉，不误关宽屏并排对照。 */
  closeRightRailOverlay(): boolean {
    if (this.rightRail.slot === null || this.rightRail.splitMode) return false;
    this.rightRail = EMPTY_RIGHT_RAIL;
    this.markDirty('rightRail');
    return true;
  }

  closeRightRail(): void {
    if (this.rightRail.slot === null) return;
    this.rightRail = EMPTY_RIGHT_RAIL;
    this.markDirty('rightRail');
  }

  // ── 壳层 UI 状态（主题、工作标签栏、命令面板、侧栏展开） ──────────────────

  setTheme(theme: ThemeMode): void {
    if (this.ui.theme === theme) return;
    this.ui = { ...this.ui, theme };
    this.markDirty('ui');
  }

  setMobileSidebarOpen(open: boolean): void {
    if (this.ui.mobileSidebarOpen === open) return;
    this.ui = { ...this.ui, mobileSidebarOpen: open };
    this.markDirty('ui');
  }

  setCommandPaletteOpen(open: boolean): void {
    if (this.ui.commandPaletteOpen === open) return;
    this.ui = { ...this.ui, commandPaletteOpen: open };
    this.markDirty('ui');
  }

  toggleProjectExpanded(projectId: string): void {
    const prev = Boolean(this.ui.expandedProjects[projectId]);
    this.ui = {
      ...this.ui,
      expandedProjects: { ...this.ui.expandedProjects, [projectId]: !prev },
    };
    this.markDirty('ui');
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
    this.markDirty('ui');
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
    this.markDirty('ui');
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
    this.markDirty('ui');
    return nextActive;
  }

  // ── 内部版本与精准增量索引维护 ────────────────────────────────────────────

  private bumpEntityVersion(entity: WsEntityType, id: string): void {
    const key = `${entity}:${id}`;
    this.entityVersions.set(key, (this.entityVersions.get(key) ?? 0) + 1);
    this.overlayCache.delete(key);
    this.markDirty(`entity:${key}`);
  }

  private recomputeIndexIfNeeded(
    entity: WsEntityType,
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
        prev.dismissed !== next.dismissed ||
        prev.updated_at !== next.updated_at;
      if (!structural) return;
      this.syncIndices(false);
      return;
    }
    if (entity === 'topic_desk' || entity === 'project' || entity === 'question' || entity === 'turn') {
      this.syncIndices(false);
    }
  }

  private syncIndices(forceNotifyAll: boolean): void {
    const prev = this.indices;
    const next = buildAllIndices({
      topics: this.tables.topic,
      topicDesks: this.tables.topic_desk,
      projects: this.tables.project,
      turns: this.tables.turn,
      questions: this.tables.question,
    });
    this.indices = next;

    if (forceNotifyAll || !sameStringArray(prev.deskTopicIds, next.deskTopicIds)) {
      this.markDirty('index:desk');
    }
    if (forceNotifyAll || !sameStringArray(prev.pinnedTopicIds, next.pinnedTopicIds)) {
      this.markDirty('index:pinned');
    }
    if (forceNotifyAll || !sameStringArray(prev.allTopicIds, next.allTopicIds)) {
      this.markDirty('index:topics');
    }
    if (forceNotifyAll || !sameStringArray(prev.projectIds, next.projectIds)) {
      this.markDirty('index:projects');
    }
    if (forceNotifyAll || !sameStringArray(prev.pendingQuestionIds, next.pendingQuestionIds)) {
      this.markDirty('index:questions');
    }
    if (forceNotifyAll || !sameStringArray(prev.activeRunIds, next.activeRunIds)) {
      this.markDirty('index:runs');
    }

    const projectKeys = new Set([...prev.projectTopicIds.keys(), ...next.projectTopicIds.keys()]);
    for (const pid of projectKeys) {
      if (
        forceNotifyAll ||
        !sameStringArray(prev.projectTopicIds.get(pid), next.projectTopicIds.get(pid) ?? EMPTY_IDS)
      ) {
        this.markDirty(`index:projectTopics:${pid}`);
      }
    }

    const topicTurnKeys = new Set([...prev.topicTurnIds.keys(), ...next.topicTurnIds.keys()]);
    for (const tid of topicTurnKeys) {
      if (
        forceNotifyAll ||
        !sameStringArray(prev.topicTurnIds.get(tid), next.topicTurnIds.get(tid) ?? EMPTY_IDS)
      ) {
        this.markDirty(`index:topicTurns:${tid}`);
      }
    }

    if (forceNotifyAll || prev.byNumber.size !== next.byNumber.size) {
      this.markDirty('index:byNumber');
    } else {
      for (const [num, id] of next.byNumber.entries()) {
        if (prev.byNumber.get(num) !== id) {
          this.markDirty('index:byNumber');
          break;
        }
      }
    }
  }
}
