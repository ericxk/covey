/**
 * 工作台业务引擎（MockWorkspaceEngine）：
 * - 严格隔离在线模式（mockOnly: false）与本地模拟模式（mockOnly: true）；
 * - 在线模式默认零 mockSeeds，直读 EntityStore 与真实 REST 接口，写操作原样透传后端并严守回滚，绝不调用 onMockApply / applyLocalDelta；
 * - 全部 21+ 项写命令与后端 web_*.py 真源契约对齐，所有非创建写操作透传 expect_rev。
 */
import type {
  HubOpRequest,
  HubOpResponse,
  HubOpTarget,
  ProjectEntity,
  QuestionEntity,
  TopicEntity,
  TurnEntity,
  WsEntityType,
} from '@v2/shared';
import { HubRequestError, type HubClient } from '@v2/net';
import {
  executeOptimisticOp,
  retryOptimisticOp,
  type EntityStore,
  type OptimisticPatch,
} from '@v2/store';
import {
  BRANCH_EXCERPT_MAX,
  codePointLength,
  truncateByCodePoints,
  validateDiscardReason,
  validateMergeText,
} from '../branch/branchLogic';
import {
  checkActiveProjectCap,
  GROUP_CREATE_TOPICS_MAX,
  GROUP_TITLE_MAX_CHARS,
  MAX_ACTIVE_PROJECTS,
  TOPIC_TITLE_MAX_CHARS,
} from '../cockpit/cockpitLogic';
import {
  buildFallbackProjectDetail,
  buildFallbackQuestionDetail,
  buildFallbackTopicTurns,
  createDemoBootstrapPayload,
  createEmptySeedBundle,
  createInitialMockSeeds,
  type MockSeedBundle,
} from './mockSeeds';
import {
  deriveButlerQueuedFromTurns,
  deriveButlerTracksFromTurns,
  extractNumericJobIdFromTurn,
  projectOnlineProjectDetail,
  projectOnlineQuestionDetail,
  projectOnlineWatchersFromStore,
  projectTurnEntityToDetail,
} from './onlineDetail';
import { isButlerTopicId, parsePositiveJobId } from './sharedLogic';
import type {
  BranchSessionDetail,
  ButlerQueuedBubble,
  ButlerTrackInfo,
  ConversationTurnDetail,
  ProjectDetail,
  QuestionDetail,
  SessionHealthInfo,
  TopicExtraDetail,
  WatcherItem,
} from './types';

export { MAX_ACTIVE_PROJECTS };

export const SAY_TEXT_MAX_CHARS = 20_000 as const;
export const CUSTODY_NOTE_MAX_CHARS = 500 as const;
export const PROJECT_TITLE_MAX_CHARS = GROUP_TITLE_MAX_CHARS;
export const BUTLER_TRACK_RESUMABLE_SEC = 1800 as const;

/** 将分组选色映射至后端 covey/core/avatars.py POOL 中的内置几何机器人头像名（不含 .png 后缀）。 */
const GROUP_COLOR_TO_AVATAR_POOL: Readonly<Record<string, string>> = {
  '#0F766E': 'bot-teal',
  '#0369A1': 'bot-cobalt',
  '#4F46E5': 'bot-violet',
  '#6D28D9': 'bot-saturn',
  '#A16207': 'bot-amber',
  '#C2410C': 'bot-coral',
  '#15803D': 'bot-emerald',
  '#475569': 'bot-berry',
};

export function mapGroupColorToAvatarName(color?: string | null): string {
  if (!color) return 'bot-teal';
  return GROUP_COLOR_TO_AVATAR_POOL[color.trim().toUpperCase()] ?? 'bot-teal';
}

export interface LaunchPreselectConfig {
  model?: string;
  effort?: string;
  workMode?: string;
}

function generateClientOpId(seqSeed: number): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `op_${Date.now()}_${seqSeed}`;
}

function readAsRecord(val: unknown): Record<string, unknown> | null {
  return val && typeof val === 'object' && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function readTrimmedStr(val: unknown): string | null {
  return typeof val === 'string' && val.trim() ? val.trim() : null;
}

const BRANCH_STATE_STORAGE_PREFIX = 'covey.v2.branch.state:';

interface PersistedBranchSnapshot {
  id: string;
  state: 'exploring' | 'merged' | 'discarded';
  persisted: boolean;
  discardReason?: string;
  mergedAt?: number;
  mergeMode?: 'next_turn' | 'immediate';
  updatedAt: number;
}

export type RecoverAction =
  | 'retry'
  | 'continue'
  | 'diagnose'
  | 'split'
  | 'stop_auto_retry'
  | 'backup';

export type WorkspaceHubClient = Pick<HubClient, 'sendOp'> &
  Partial<
    Pick<
      HubClient,
      'getTopic' | 'getTopicByNumber' | 'getTopicTurns' | 'getTurnSteps' | 'getProject' | 'getQuestion'
    >
  >;

export interface MockWorkspaceOptions {
  /** 仅单测或显式离线演示设为 true；线上默认 false，严禁走本地假成功。 */
  mockOnly?: boolean;
  nowSec?: () => number;
}

export class MockWorkspaceEngine {
  private readonly store: EntityStore;
  private readonly hubClient?: WorkspaceHubClient;
  private readonly mockOnly: boolean;
  private readonly nowSec: () => number;
  private readonly listeners = new Set<() => void>();
  private readonly scopeListeners = new Map<string, Set<() => void>>();
  private readonly scopeVersions = new Map<string, number>();
  private readonly stoppingKeys = new Set<string>();
  private readonly resumableButlerTracks = new Map<string, ButlerTrackInfo>();
  private readonly remoteTurnsByTopic = new Map<string, ConversationTurnDetail[]>();
  private readonly remoteProjectById = new Map<string, unknown>();
  private readonly remoteQuestionById = new Map<string, unknown>();
  private readonly remoteTopicById = new Map<string, TopicEntity>();
  private readonly projectLeadTopicIdByProject = new Map<string, string>();
  private readonly retryCallbacks = new Map<string, (res: HubOpResponse) => void>();
  private readonly inflightLoads = new Map<string, Promise<void>>();
  private butlerTopicId: string | null = null;
  private launchPreselect: LaunchPreselectConfig = {};
  private unsubCursor: (() => void) | null = null;
  private lastGeneration = '';
  private cacheEpoch = 0;
  private version = 0;
  private demoLoaded = false;
  private seeds: MockSeedBundle;
  private nextLocalNumber = 120;
  private nextLocalId = 1;

  constructor(
    store: EntityStore,
    hubClient?: WorkspaceHubClient,
    options?: MockWorkspaceOptions,
  ) {
    this.store = store;
    this.hubClient = hubClient;
    this.mockOnly = Boolean(options?.mockOnly);
    this.nowSec = options?.nowSec ?? (() => Math.floor(Date.now() / 1000));
    this.seeds = createEmptySeedBundle();
    this.lastGeneration = this.store.getCursorMeta().generation;
    this.attachStoreSubscription();
  }

  /** 对称挂载 EntityStore 游标订阅（StrictMode 二次挂载时自动重连，仅真实跨代切换才清远端缓存）。 */
  attachStoreSubscription(): void {
    if (this.unsubCursor) return;
    this.unsubCursor = this.store.subscribeKey('cursor', () => {
      const nextGen = this.store.getCursorMeta().generation;
      if (nextGen && nextGen !== this.lastGeneration) {
        const hadGeneration = Boolean(this.lastGeneration);
        this.lastGeneration = nextGen;
        if (hadGeneration) {
          this.invalidateRemoteCaches();
          return;
        }
      }
      // 游标推进时唤醒在线守候项投影（EntityStore.timers 更新会推高游标）
      this.notifyScopes(['watchers']);
    });
  }

  dispose(): void {
    this.unsubCursor?.();
    this.unsubCursor = null;
    this.inflightLoads.clear();
  }

  /** 注册服务端返回的真实管家话题 ID（待 M2-P2 BootstrapPayload 对齐 butler_topic_id 后自动注入）。 */
  setButlerTopicId(topicId: string | null): void {
    this.butlerTopicId = topicId?.trim() || null;
  }

  /** 注册服务端下发的发起预选模型/档位配置（避免前端硬编码单机型默认模型）。 */
  setLaunchPreselect(config: LaunchPreselectConfig): void {
    this.launchPreselect = { ...config };
  }

  /** 解析指定专项的真实负责人话题 ID（仅返回后端下发的真实 ID，绝不伪造 project:<pid>）。 */
  getProjectLeadTopicId(projectId: string): string | null {
    const cached = this.projectLeadTopicIdByProject.get(projectId);
    if (cached) return cached;
    const rawRest = readAsRecord(this.remoteProjectById.get(projectId));
    const fromRest =
      readTrimmedStr(rawRest?.lead_topic_id) ?? readTrimmedStr(rawRest?.lead_topic_key);
    if (fromRest) {
      this.projectLeadTopicIdByProject.set(projectId, fromRest);
      return fromRest;
    }
    const entity = readAsRecord(this.store.getEntity('project', projectId));
    const fromEntity =
      readTrimmedStr(entity?.lead_topic_id) ?? readTrimmedStr(entity?.lead_topic_key);
    if (fromEntity) {
      this.projectLeadTopicIdByProject.set(projectId, fromEntity);
      return fromEntity;
    }
    return null;
  }

  /** 解析真实管家话题 ID（优先显式注入，其次从 EntityStore 非字面量管家轮次反推，绝不返回字面量 "butler"）。 */
  getButlerTopicId(): string | null {
    if (this.butlerTopicId && this.butlerTopicId !== 'butler') {
      return this.butlerTopicId;
    }
    for (const runId of this.store.getActiveRunIds()) {
      const turn = this.store.getEntity('turn', runId);
      const extra = readAsRecord(turn);
      const candidate = readTrimmedStr(extra?.butler_topic_id);
      if (candidate && candidate !== 'butler') {
        this.butlerTopicId = candidate;
        return candidate;
      }
    }
    return null;
  }

  isMockOnly(): boolean {
    return this.mockOnly;
  }

  /** 是否处于离线演示或本地模拟态（demoLoaded 或 mockOnly 均启用本地演示数据与对话）。 */
  isDemoOrMock(): boolean {
    return this.mockOnly || this.demoLoaded;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getVersion = (): number => this.version;

  subscribeScope(scope: string, listener: () => void): () => void {
    let bucket = this.scopeListeners.get(scope);
    if (!bucket) {
      bucket = new Set();
      this.scopeListeners.set(scope, bucket);
    }
    bucket.add(listener);
    return () => {
      const set = this.scopeListeners.get(scope);
      if (!set) return;
      set.delete(listener);
      if (set.size === 0) this.scopeListeners.delete(scope);
    };
  }

  getScopeVersion(scope: string): number {
    return this.scopeVersions.get(scope) ?? 0;
  }

  private notifyScopes(scopes: readonly string[]): void {
    this.version += 1;
    const toCall = new Set<() => void>();
    for (const scope of scopes) {
      this.scopeVersions.set(scope, (this.scopeVersions.get(scope) ?? 0) + 1);
      const bucket = this.scopeListeners.get(scope);
      if (bucket) {
        for (const fn of bucket) toCall.add(fn);
      }
    }
    for (const fn of this.listeners) {
      toCall.add(fn);
    }
    for (const fn of toCall) {
      fn();
    }
  }

  private invalidateRemoteCaches(): void {
    this.cacheEpoch += 1;
    this.remoteTurnsByTopic.clear();
    this.remoteProjectById.clear();
    this.remoteQuestionById.clear();
    this.remoteTopicById.clear();
    this.projectLeadTopicIdByProject.clear();
    this.inflightLoads.clear();
    this.retryCallbacks.clear();
    if (!this.demoLoaded) {
      this.seeds.branchesByOrigin = {};
    }
    const scopes = new Set<string>(this.scopeListeners.keys());
    scopes.add('cache:epoch');
    this.notifyScopes(Array.from(scopes));
  }

  /** 将内置演示数据载入 EntityStore（仅离线演示点击或单测显式调用；不改变 mockOnly 标记）。 */
  loadDemoBootstrap(): void {
    const now = this.nowSec();
    this.seeds = createInitialMockSeeds(now);
    this.demoLoaded = true;
    this.store.applyBootstrap(createDemoBootstrapPayload(now));
    this.store.setConnState('live');
    this.lastGeneration = this.store.getCursorMeta().generation;
    this.notifyScopes(Array.from(this.scopeListeners.keys()));
  }

  isStopping(key: string): boolean {
    return this.stoppingKeys.has(key);
  }

  cacheFetchedTopic(topic: TopicEntity): void {
    if (!topic?.id) return;
    this.remoteTopicById.set(topic.id, topic);
    this.notifyScopes([`topic:${topic.id}`]);
  }

  getCachedTopic(topicId: string): TopicEntity | null {
    return this.remoteTopicById.get(topicId) ?? null;
  }

  // ── 在线模式按需只读 REST 加载（不推高 EntityStore seq/rev） ────────────────

  async loadTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity | null> {
    const existing = this.store.getEntity('topic', topicId) ?? this.remoteTopicById.get(topicId);
    if (existing) return existing;
    if (this.mockOnly || !this.hubClient?.getTopic) return null;
    const epoch = this.cacheEpoch;
    const loaded = await this.hubClient.getTopic(topicId, signal);
    if (epoch !== this.cacheEpoch) {
      if (signal?.aborted) return null;
      return this.loadTopic(topicId, signal);
    }
    if (loaded?.id) {
      this.remoteTopicById.set(loaded.id, loaded);
      this.hydrateBranchFromTopicRaw(loaded);
      this.notifyScopes([`topic:${loaded.id}`, `branch:${loaded.id}`]);
      return loaded;
    }
    return null;
  }

  async loadTopicTurns(topicId: string, signal?: AbortSignal): Promise<void> {
    if (this.mockOnly || this.demoLoaded || !this.hubClient?.getTopicTurns) return;
    // 严禁把伪造的 project:<pid> 当作 topic_id 发往 /api/v1/topics/:id/turns
    if (!topicId || topicId.startsWith('project:')) return;
    const loadKey = `turns:${topicId}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) return existing;
    const epoch = this.cacheEpoch;
    const p = this.hubClient
      .getTopicTurns(topicId, { signal })
      .then((res) => {
        if (epoch !== this.cacheEpoch) return;
        const items = Array.isArray(res?.items) ? res.items : [];
        const butlerId = this.getButlerTopicId();
        const mapped = items.map((t) =>
          projectTurnEntityToDetail(t, this.store.getTurnSteps(t.job_key), butlerId),
        );
        this.remoteTurnsByTopic.set(topicId, mapped);
        this.notifyScopes([`turns:${topicId}`]);
      })
      .catch(() => {
        /* REST 404/网络暂不可用时保留真实空态，绝不编造虚假对话 */
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    return p;
  }

  async loadProjectDetail(projectId: string, signal?: AbortSignal): Promise<void> {
    if (this.mockOnly || this.demoLoaded || !this.hubClient?.getProject) return;
    const loadKey = `project:${projectId}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) return existing;
    const epoch = this.cacheEpoch;
    const p = this.hubClient
      .getProject(projectId, signal)
      .then((res) => {
        if (epoch !== this.cacheEpoch || !res) return;
        this.remoteProjectById.set(projectId, res);
        const raw = readAsRecord(res);
        const leadTopicId =
          readTrimmedStr(raw?.lead_topic_id) ?? readTrimmedStr(raw?.lead_topic_key);
        if (leadTopicId) {
          this.projectLeadTopicIdByProject.set(projectId, leadTopicId);
        }
        this.notifyScopes([`project:${projectId}`]);
      })
      .catch(() => {
        /* 保持 EntityStore 真实投影 */
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    return p;
  }

  async loadQuestionDetail(questionId: string, signal?: AbortSignal): Promise<void> {
    if (this.mockOnly || this.demoLoaded || !this.hubClient?.getQuestion) return;
    const q = this.store.getEntity('question', questionId);
    if (!q?.token) return;
    const loadKey = `question:${questionId}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) return existing;
    const epoch = this.cacheEpoch;
    const p = this.hubClient
      .getQuestion(q.token, signal)
      .then((res) => {
        if (epoch !== this.cacheEpoch || !res) return;
        this.remoteQuestionById.set(questionId, res);
        this.notifyScopes([`question:${questionId}`]);
      })
      .catch(() => {
        /* 保持 EntityStore 真实投影，不伪造选项 */
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    return p;
  }

  // ── 只读详情投影（在线模式严守 EntityStore + REST 真源，绝不泄 mockSeeds） ────

  private getStoreTurnsForTopic(topicId: string): TurnEntity[] {
    const ids = new Set<string>(this.store.getTopicTurnIds(topicId));
    for (const runId of this.store.getActiveRunIds()) {
      const run = this.store.getEntity('turn', runId);
      if (run && run.topic_id === topicId) ids.add(run.id);
    }
    const turns: TurnEntity[] = [];
    for (const id of ids) {
      const t = this.store.getEntity('turn', id);
      if (t) turns.push(t);
    }
    return turns.sort((a, b) => a.started_at - b.started_at || a.id.localeCompare(b.id));
  }

  resolveTurnJobId(turn: TurnEntity): string {
    const direct = extractNumericJobIdFromTurn(turn);
    if (direct) return direct;
    if (this.demoLoaded) {
      const trackMatch = this.seeds.butlerTracks.find(
        (tr) => tr.jobKey === turn.job_key || tr.turnId === turn.id,
      );
      if (trackMatch) return trackMatch.jobId;
      const list = this.seeds.turnsByTopic[turn.topic_id];
      const turnMatch = list?.find((item) => item.jobKey === turn.job_key || item.id === turn.id);
      if (turnMatch) return turnMatch.jobId;
    }
    return '';
  }

  getTopicTurns(topicId: string): readonly ConversationTurnDetail[] {
    if (this.demoLoaded) {
      const seeded = this.seeds.turnsByTopic[topicId];
      if (seeded) return seeded;
      const topic = this.store.getEntity('topic', topicId);
      if (!topic) return [];
      const fallback = buildFallbackTopicTurns(topic);
      this.seeds.turnsByTopic[topicId] = fallback;
      return fallback;
    }
    const remote = this.remoteTurnsByTopic.get(topicId) ?? [];
    const liveTurns = this.getStoreTurnsForTopic(topicId);
    if (liveTurns.length === 0) return remote;
    const byId = new Map<string, ConversationTurnDetail>();
    for (const item of remote) byId.set(item.id, item);
    const butlerId = this.getButlerTopicId();
    for (const t of liveTurns) {
      const projected = projectTurnEntityToDetail(t, this.store.getTurnSteps(t.job_key), butlerId);
      const prev = byId.get(t.id);
      byId.set(t.id, prev ? { ...prev, ...projected, text: projected.text || prev.text } : projected);
    }
    return Array.from(byId.values()).sort(
      (a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id),
    );
  }

  getQuestionDetail(questionId: string): QuestionDetail | null {
    if (this.demoLoaded) {
      const seeded = this.seeds.questionsById[questionId];
      if (seeded) return seeded;
      const q = this.store.getEntity('question', questionId);
      if (!q) return null;
      const built = buildFallbackQuestionDetail(
        q,
        (id) => this.store.getEntity('topic', id),
        (num) => this.store.getTopicIdByNumber(num),
      );
      this.seeds.questionsById[questionId] = built;
      return built;
    }
    const q = this.store.getEntity('question', questionId);
    if (!q) return null;
    return projectOnlineQuestionDetail(
      q,
      (id) => this.store.getEntity('topic', id),
      (num) => this.store.getTopicIdByNumber(num),
      this.remoteQuestionById.get(questionId),
    );
  }

  getProjectDetail(projectId: string): ProjectDetail | null {
    if (this.demoLoaded) {
      const seeded = this.seeds.projectsById[projectId];
      if (seeded) return seeded;
      const proj = this.store.getEntity('project', projectId);
      if (!proj) return null;
      const childTopics = this.store
        .getProjectTopicIds(projectId)
        .map((tid) => this.store.getEntity('topic', tid))
        .filter((t): t is TopicEntity => Boolean(t));
      const built = buildFallbackProjectDetail(proj, childTopics);
      this.seeds.projectsById[projectId] = built;
      return built;
    }
    const proj = this.store.getEntity('project', projectId);
    if (!proj) return null;
    const childTopics = this.store
      .getProjectTopicIds(projectId)
      .map((tid) => this.store.getEntity('topic', tid))
      .filter((t): t is TopicEntity => Boolean(t));
    return projectOnlineProjectDetail(proj, childTopics, this.remoteProjectById.get(projectId));
  }

  getTopicExtra(topicId: string): TopicExtraDetail {
    const existing = this.seeds.topicExtras[topicId];
    if (existing) return existing;
    const topic = this.store.getEntity('topic', topicId) ?? this.remoteTopicById.get(topicId);
    return {
      topicId,
      canBranch: true,
      idleSinceSec: topic?.updated_at ?? this.nowSec(),
      steps: [],
      pendingBranchNotes: [],
    };
  }

  getButlerTracks(): readonly ButlerTrackInfo[] {
    if (this.demoLoaded) return this.seeds.butlerTracks;
    const realButlerId = this.getButlerTopicId();
    const turns = realButlerId
      ? [
          ...this.getStoreTurnsForTopic(realButlerId),
          ...this.getStoreTurnsForTopic('butler'),
        ]
      : this.getStoreTurnsForTopic('butler');
    const dedup = Array.from(new Map(turns.map((t) => [t.id, t])).values());
    return deriveButlerTracksFromTurns(dedup, this.resumableButlerTracks, this.nowSec(), realButlerId);
  }

  getButlerQueued(): readonly ButlerQueuedBubble[] {
    if (this.demoLoaded) return this.seeds.butlerQueued;
    const realButlerId = this.getButlerTopicId();
    const turns = realButlerId
      ? [
          ...this.getStoreTurnsForTopic(realButlerId),
          ...this.getStoreTurnsForTopic('butler'),
        ]
      : this.getStoreTurnsForTopic('butler');
    const dedup = Array.from(new Map(turns.map((t) => [t.id, t])).values());
    return deriveButlerQueuedFromTurns(dedup, realButlerId);
  }

  getWatchers(topicId?: string | null): readonly WatcherItem[] {
    const source = this.demoLoaded
      ? this.seeds.watchers
      : projectOnlineWatchersFromStore(this.store);
    if (!topicId || topicId === 'global' || topicId === 'butler') {
      return source;
    }
    return source.filter((w) => !w.topicId || w.topicId === topicId);
  }

  getSessionHealth(scopeKey: string): SessionHealthInfo | null {
    if (!this.demoLoaded) {
      return this.seeds.sessionHealthByScope[scopeKey] ?? null;
    }
    return this.seeds.sessionHealthByScope[scopeKey] ?? this.seeds.sessionHealthByScope.global ?? null;
  }

  private branchStorageKey(originTopicId: string): string {
    const gen = this.store.getCursorMeta().generation || 'default';
    return `${BRANCH_STATE_STORAGE_PREFIX}${gen}:${originTopicId}`;
  }

  private readPersistedBranchState(originTopicId: string): PersistedBranchSnapshot | null {
    if (this.mockOnly || this.demoLoaded || typeof window === 'undefined') return null;
    try {
      const raw = window.sessionStorage.getItem(this.branchStorageKey(originTopicId));
      if (!raw) return null;
      const parsed = JSON.parse(raw) as Partial<PersistedBranchSnapshot>;
      if (
        typeof parsed.id === 'string' &&
        (parsed.state === 'exploring' || parsed.state === 'merged' || parsed.state === 'discarded')
      ) {
        return {
          id: parsed.id,
          state: parsed.state,
          persisted: Boolean(parsed.persisted),
          discardReason: typeof parsed.discardReason === 'string' ? parsed.discardReason : undefined,
          mergedAt: typeof parsed.mergedAt === 'number' ? parsed.mergedAt : undefined,
          mergeMode:
            parsed.mergeMode === 'next_turn' || parsed.mergeMode === 'immediate'
              ? parsed.mergeMode
              : undefined,
          updatedAt: typeof parsed.updatedAt === 'number' ? parsed.updatedAt : this.nowSec(),
        };
      }
    } catch {
      /* sessionStorage 不可用时退回内存态 */
    }
    return null;
  }

  private writePersistedBranchState(branch: BranchSessionDetail): void {
    if (this.mockOnly || this.demoLoaded || typeof window === 'undefined') return;
    if (!branch.persisted) return;
    try {
      const snap: PersistedBranchSnapshot = {
        id: branch.id,
        state: branch.state,
        persisted: true,
        discardReason: branch.discardReason,
        mergedAt: branch.mergedAt,
        mergeMode: branch.mergeMode,
        updatedAt: branch.updatedAt,
      };
      window.sessionStorage.setItem(
        this.branchStorageKey(branch.originTopicId),
        JSON.stringify(snap),
      );
    } catch {
      /* 静默忽略浏览器隐私模式配额错误 */
    }
  }

  private clearPersistedBranchState(originTopicId: string): void {
    if (typeof window === 'undefined') return;
    try {
      window.sessionStorage.removeItem(this.branchStorageKey(originTopicId));
    } catch {
      /* 静默忽略 */
    }
  }

  /**
   * 双向兼容从服务端话题实体恢复共创分支元数据：
   * 1) 原话题挂 branch_topic_id / branch_state；
   * 2) 后端 web_collect.py 实际路径：分支话题自身挂 branched_from + branch.state（或 branch_state）。
   */
  private hydrateBranchFromTopicRaw(topic: TopicEntity): void {
    const raw = readAsRecord(topic);
    if (!raw) return;

    // 方向 A：挂在分支话题上的 branched_from + branch.state（后端真实挂载方向）
    const branchObj = readAsRecord(raw.branch);
    const branchedFrom =
      readTrimmedStr(raw.branched_from) ??
      readTrimmedStr(branchObj?.origin_topic_id) ??
      readTrimmedStr(branchObj?.from_topic);
    const stateFromBranch = branchObj?.state ?? raw.branch_state;
    if (
      branchedFrom &&
      (stateFromBranch === 'exploring' ||
        stateFromBranch === 'merged' ||
        stateFromBranch === 'discarded')
    ) {
      const origin =
        this.store.getEntity('topic', branchedFrom) ?? this.remoteTopicById.get(branchedFrom);
      const existing = this.seeds.branchesByOrigin[branchedFrom];
      if (!existing || existing.state === 'exploring') {
        const hydrated: BranchSessionDetail = {
          id: topic.id,
          originTopicId: branchedFrom,
          originNumber: origin?.number ?? null,
          originTitle: origin?.title || '原话题',
          state: stateFromBranch,
          quiet: true,
          persisted: true,
          excerpt: existing?.excerpt ?? origin?.summary ?? topic.summary ?? '',
          createdAt: existing?.createdAt ?? topic.updated_at,
          updatedAt: topic.updated_at,
          discardReason:
            readTrimmedStr(branchObj?.discard_reason) ??
            readTrimmedStr(raw.branch_discard_reason) ??
            existing?.discardReason,
          turns: existing?.turns ?? [],
        };
        this.seeds.branchesByOrigin[branchedFrom] = hydrated;
        this.writePersistedBranchState(hydrated);
      }
      return;
    }

    // 方向 B：原话题直接挂 branch_topic_id / branch_state
    const branchId = readTrimmedStr(raw.branch_topic_id) ?? readTrimmedStr(raw.branch_id);
    const branchState = raw.branch_state;
    if (
      branchId &&
      (branchState === 'exploring' || branchState === 'merged' || branchState === 'discarded')
    ) {
      const existing = this.seeds.branchesByOrigin[topic.id];
      if (!existing || existing.state === 'exploring') {
        const hydrated: BranchSessionDetail = {
          id: branchId,
          originTopicId: topic.id,
          originNumber: topic.number ?? null,
          originTitle: topic.title || '原话题',
          state: branchState,
          quiet: true,
          persisted: true,
          excerpt: existing?.excerpt ?? topic.summary ?? '',
          createdAt: existing?.createdAt ?? topic.updated_at,
          updatedAt: topic.updated_at,
          discardReason: readTrimmedStr(raw.branch_discard_reason) ?? existing?.discardReason,
          turns: existing?.turns ?? [],
        };
        this.seeds.branchesByOrigin[topic.id] = hydrated;
        this.writePersistedBranchState(hydrated);
      }
    }
  }

  getBranchForOrigin(originTopicId: string): BranchSessionDetail | null {
    const existing = this.seeds.branchesByOrigin[originTopicId];
    if (existing) return existing;
    const topic = this.store.getEntity('topic', originTopicId) ?? this.remoteTopicById.get(originTopicId);
    if (topic) {
      this.hydrateBranchFromTopicRaw(topic);
      if (this.seeds.branchesByOrigin[originTopicId]) {
        return this.seeds.branchesByOrigin[originTopicId];
      }
    }
    // 兼容扫描实体库与冷缓存中挂有 branched_from === originTopicId 的后端分支话题
    for (const tid of this.store.getAllTopicIds()) {
      const candidate = this.store.getEntity('topic', tid);
      if (candidate) this.hydrateBranchFromTopicRaw(candidate);
      if (this.seeds.branchesByOrigin[originTopicId]) {
        return this.seeds.branchesByOrigin[originTopicId];
      }
    }
    for (const candidate of this.remoteTopicById.values()) {
      this.hydrateBranchFromTopicRaw(candidate);
      if (this.seeds.branchesByOrigin[originTopicId]) {
        return this.seeds.branchesByOrigin[originTopicId];
      }
    }
    const persisted = this.readPersistedBranchState(originTopicId);
    if (!persisted) return null;
    const restored: BranchSessionDetail = {
      id: persisted.id,
      originTopicId,
      originNumber: topic?.number ?? null,
      originTitle: topic?.title ?? '原话题',
      state: persisted.state,
      quiet: true,
      persisted: persisted.persisted,
      excerpt: topic?.summary ?? '',
      createdAt: persisted.updatedAt,
      updatedAt: persisted.updatedAt,
      mergedAt: persisted.mergedAt,
      mergeMode: persisted.mergeMode,
      discardReason: persisted.discardReason,
      turns: [],
    };
    this.seeds.branchesByOrigin[originTopicId] = restored;
    return restored;
  }

  getBranchById(branchId: string): BranchSessionDetail | null {
    for (const item of Object.values(this.seeds.branchesByOrigin)) {
      if (item.id === branchId) return item;
    }
    return null;
  }

  countActiveProjects(): number {
    const projects = this.store
      .getProjectIds()
      .map((pid) => this.store.getEntity('project', pid))
      .filter((p): p is ProjectEntity => Boolean(p));
    return checkActiveProjectCap(projects).activeCount;
  }

  assertActiveProjectCap(targetProjectId?: string | null): void {
    const projects = this.store
      .getProjectIds()
      .map((pid) => this.store.getEntity('project', pid))
      .filter((p): p is ProjectEntity => Boolean(p));
    const verdict = checkActiveProjectCap(projects, targetProjectId);
    if (!verdict.ok) {
      throw new Error(verdict.error ?? `活跃专项已达上限（${MAX_ACTIVE_PROJECTS}）`);
    }
  }

  // ── 统一幂等写通道：在线模式绝不走 Mock 降级，绝不篡改 seq/rev ──────────────

  private resolveExpectRev(entity: WsEntityType, id?: string | null): number | undefined {
    if (!id) return undefined;
    const raw = this.store.getRawEntity(entity, id);
    if (raw && typeof raw.rev === 'number' && Number.isFinite(raw.rev)) {
      return raw.rev;
    }
    if (entity === 'topic') {
      const cold = this.remoteTopicById.get(id);
      if (cold && typeof cold.rev === 'number' && Number.isFinite(cold.rev)) {
        return cold.rev;
      }
    }
    return undefined;
  }

  private resolveScopeTargetAndRev(scopeKey: string): {
    target: HubOpTarget;
    targetRoom?: string;
    expectRev?: number;
  } {
    if (isButlerTopicId(scopeKey, this.getButlerTopicId())) {
      const realButlerId = this.getButlerTopicId();
      const butlerTurns = [
        ...(realButlerId ? this.getStoreTurnsForTopic(realButlerId) : []),
        ...this.getStoreTurnsForTopic('butler'),
      ];
      const turnRev = butlerTurns[0]?.rev;
      return {
        target: realButlerId ? { topic_id: realButlerId } : {},
        targetRoom: 'butler',
        expectRev:
          (realButlerId ? this.resolveExpectRev('topic', realButlerId) : undefined) ??
          this.resolveExpectRev('topic', 'butler') ??
          turnRev,
      };
    }
    if (scopeKey.startsWith('project:')) {
      const pid = scopeKey.slice('project:'.length);
      const leadTopicId = this.getProjectLeadTopicId(pid);
      return {
        target: leadTopicId ? { topic_id: leadTopicId, project_id: pid } : { project_id: pid },
        targetRoom: `lead:${pid}`,
        expectRev:
          (leadTopicId ? this.resolveExpectRev('topic', leadTopicId) : undefined) ??
          this.resolveExpectRev('project', pid),
      };
    }
    return {
      target: { topic_id: scopeKey },
      expectRev: this.resolveExpectRev('topic', scopeKey),
    };
  }

  /**
   * 强校验需要真实 topic_id 的写命令目标（stop / queue_edit / switch / recover）：
   * 在线模式下绝不发送伪造的 project:<pid>、缺失 topic_id 或字面量 "butler"，
   * 改为读取真实 lead_topic_id / butler_topic_id，缺失时明确拦截并说明待 M2-P2 对齐的字段。
   */
  private resolveRequiredTopicTarget(
    scopeKey: string,
    opts?: { matchedTurn?: TurnEntity; actionLabel?: string },
  ): { target: HubOpTarget; expectRev?: number } {
    const label = opts?.actionLabel ?? '该操作';
    if (isButlerTopicId(scopeKey, this.getButlerTopicId())) {
      const turnTopicId =
        opts?.matchedTurn?.topic_id && opts.matchedTurn.topic_id !== 'butler'
          ? opts.matchedTurn.topic_id
          : null;
      const realButlerId = turnTopicId ?? this.getButlerTopicId();
      if (!this.mockOnly && !realButlerId) {
        throw new Error(
          `当前启动数据尚未提供管家真实话题标识（butler_topic_id），暂无法在线执行${label}`,
        );
      }
      const tid = realButlerId ?? 'butler';
      const fallbackTurnRev =
        this.getStoreTurnsForTopic(tid)[0]?.rev ?? this.getStoreTurnsForTopic('butler')[0]?.rev;
      return {
        target: { topic_id: tid },
        expectRev:
          opts?.matchedTurn?.rev ??
          this.resolveExpectRev('topic', tid) ??
          this.resolveExpectRev('topic', 'butler') ??
          fallbackTurnRev,
      };
    }
    if (scopeKey.startsWith('project:')) {
      const pid = scopeKey.slice('project:'.length);
      const leadTopicId = this.getProjectLeadTopicId(pid);
      if (!this.mockOnly && !leadTopicId) {
        throw new Error(
          `该专项尚未返回负责人话题标识（lead_topic_id），暂无法在线执行${label}`,
        );
      }
      return {
        target: leadTopicId ? { topic_id: leadTopicId, project_id: pid } : { project_id: pid },
        expectRev:
          opts?.matchedTurn?.rev ??
          (leadTopicId ? this.resolveExpectRev('topic', leadTopicId) : undefined) ??
          this.resolveExpectRev('project', pid),
      };
    }
    return {
      target: { topic_id: scopeKey },
      expectRev: opts?.matchedTurn?.rev ?? this.resolveExpectRev('topic', scopeKey),
    };
  }

  private patchColdTopicCache(topicId: string, patch: Partial<TopicEntity>): void {
    const cached = this.remoteTopicById.get(topicId);
    if (!cached) return;
    this.remoteTopicById.set(topicId, { ...cached, ...patch });
    this.notifyScopes([`topic:${topicId}`]);
  }

  private applyLocalDelta(
    entity: WsEntityType,
    id: string,
    op: 'upsert' | 'delete',
    patch?: Record<string, unknown>,
  ): { generation: string; seq: number } {
    const cursor = this.store.getCursorMeta();
    const generation = cursor.generation || 'gen-v2-demo';
    const nextSeq = cursor.seq + 1;
    const raw = this.store.getRawEntity(entity, id);
    const nextRev = (raw?.rev ?? 0) + 1;
    this.store.applyDelta({
      t: 'delta',
      generation,
      seq: nextSeq,
      entity,
      id,
      op,
      rev: nextRev,
      patch,
    });
    this.store.flush();
    return { generation, seq: nextSeq };
  }

  private createOpAdapter(
    onMockApply: () => { generation: string; seq: number; result?: Record<string, unknown> },
  ): Pick<HubClient, 'sendOp'> {
    return {
      sendOp: async (
        req: HubOpRequest,
        opId?: string,
        signal?: AbortSignal,
      ): Promise<HubOpResponse> => {
        const resolvedOpId = opId || `op_${Date.now()}_${this.nextLocalId++}`;
        if (!this.mockOnly) {
          if (!this.hubClient) {
            throw new HubRequestError(503, {
              code: 'hub_unavailable',
              message: '未连接到工作台服务，请检查连接后重试',
            });
          }
          // 在线模式：原样透传后端回执，绝不调 onMockApply / applyLocalDelta，绝不吞错！
          return this.hubClient.sendOp(req, resolvedOpId, signal);
        }
        const applied = onMockApply();
        return {
          op_id: resolvedOpId,
          ok: true,
          generation: applied.generation,
          seq: applied.seq,
          result: applied.result,
        };
      },
    };
  }

  async runOp(
    req: HubOpRequest,
    onMockApply: () => { generation: string; seq: number; result?: Record<string, unknown> },
    opts?: {
      patch?: OptimisticPatch;
      scopes?: readonly string[];
      onAfterAck?: (res: HubOpResponse) => void;
    },
  ): Promise<HubOpResponse> {
    const opId = generateClientOpId(this.nextLocalId++);
    const adapter = this.createOpAdapter(onMockApply);
    if (opts?.onAfterAck || (opts?.scopes && opts.scopes.length > 0)) {
      this.retryCallbacks.set(opId, (res) => {
        opts?.onAfterAck?.(res);
        if (opts?.scopes && opts.scopes.length > 0) {
          this.notifyScopes(opts.scopes);
        }
      });
    }
    try {
      const res = await executeOptimisticOp(this.store, adapter, req, {
        opId,
        ...(opts?.patch ? { patch: opts.patch } : {}),
      });
      this.retryCallbacks.delete(opId);
      opts?.onAfterAck?.(res);
      this.notifyScopes(opts?.scopes ?? []);
      return res;
    } catch (err) {
      // 保留失败操作的重试后置副作用，供 FailedOpsRetryBar 经引擎按原 opId 幂等重试时完整补执行
      throw err;
    }
  }

  /** 经引擎按原 opId 幂等重试失败写操作，成功后补跑业务副作用（跳页、锁态、关标签等）。 */
  async retryFailedOp(opId: string): Promise<HubOpResponse | null> {
    if (!this.hubClient) {
      throw new HubRequestError(503, {
        code: 'hub_unavailable',
        message: '未连接到工作台服务，请检查连接后重试',
      });
    }
    const res = await retryOptimisticOp(this.store, this.hubClient, opId);
    if (res) {
      const cb = this.retryCallbacks.get(opId);
      this.retryCallbacks.delete(opId);
      cb?.(res);
    }
    return res;
  }

  dismissFailedOp(opId: string): void {
    this.retryCallbacks.delete(opId);
    this.store.dismissOp(opId);
  }

  private currentCursor(): { generation: string; seq: number } {
    const c = this.store.getCursorMeta();
    return { generation: c.generation || 'gen-v2-demo', seq: c.seq };
  }

  private ensureTopicExtra(topicId: string): TopicExtraDetail {
    const existing = this.seeds.topicExtras[topicId];
    if (existing) return existing;
    const topic = this.store.getEntity('topic', topicId);
    const created: TopicExtraDetail = {
      topicId,
      canBranch: true,
      idleSinceSec: topic?.updated_at ?? this.nowSec(),
      steps: [],
      pendingBranchNotes: [],
    };
    this.seeds.topicExtras[topicId] = created;
    return created;
  }

  // ── 话题、消息、问题卡与排队写命令（全部对齐后端真源契约 + expect_rev） ──────

  async launchTopic(input: {
    title: string;
    prompt?: string;
    projectId?: string | null;
    model?: string;
    effort?: string;
    workMode?: string;
    fromTopic?: string;
    fromSeq?: number;
    excerpt?: string;
  }): Promise<string> {
    const cleanTitle = input.title.trim();
    const cleanPrompt = (input.prompt ?? '').trim();
    const combinedText =
      cleanTitle && cleanPrompt
        ? `${cleanTitle}\n\n${cleanPrompt}`
        : cleanTitle || cleanPrompt;
    if (!combinedText) {
      throw new Error('请输入话题标题或第一句说明');
    }
    if (codePointLength(combinedText) > SAY_TEXT_MAX_CHARS) {
      throw new Error(`发起正文不能超过 ${SAY_TEXT_MAX_CHARS} 字`);
    }
    const now = this.nowSec();
    const num = this.nextLocalNumber++;
    const localTopicId = `t_${num}`;
    const displayTitle = cleanTitle || truncateByCodePoints(cleanPrompt, TOPIC_TITLE_MAX_CHARS).text;
    const model = input.model?.trim() || this.launchPreselect.model?.trim() || undefined;
    const effort = input.effort?.trim() || this.launchPreselect.effort?.trim() || undefined;
    const workMode = input.workMode?.trim() || this.launchPreselect.workMode?.trim() || undefined;

    // 不硬编码单机型默认模型；未显式选择且无服务端预选时省略 model/effort 由后端按本机默认配置补齐
    const payload: Record<string, unknown> = {
      text: combinedText,
    };
    if (model) payload.model = model;
    if (effort) payload.effort = effort;
    if (workMode) payload.work_mode = workMode;
    if (input.projectId) payload.project_key = input.projectId;
    if (input.fromTopic) {
      payload.from_topic = input.fromTopic;
      if (input.fromSeq !== undefined && Number.isSafeInteger(input.fromSeq) && input.fromSeq >= 1) {
        payload.from_seq = input.fromSeq;
      }
      if (input.excerpt?.trim()) {
        payload.excerpt = truncateByCodePoints(input.excerpt.trim(), BRANCH_EXCERPT_MAX).text;
      }
    }

    const res = await this.runOp(
      {
        kind: 'launch',
        target: {},
        payload,
      },
      () => {
        const cur = this.applyLocalDelta('topic', localTopicId, 'upsert', {
          id: localTopicId,
          number: num,
          title: displayTitle,
          tone: cleanPrompt ? 'running' : 'idle',
          project_id: input.projectId ?? null,
          custody: 'owner',
          pinned_at: null,
          unread: false,
          dismissed: false,
          updated_at: now,
          summary: cleanPrompt || '新话题已就绪，可直接开始对话。',
        });
        this.applyLocalDelta('topic_desk', localTopicId, 'upsert', {
          id: `desk_${localTopicId}`,
          topic_id: localTopicId,
          in_desk: true,
          custody: 'owner',
          unread: false,
          closed: false,
          updated_at: now,
        });
        this.seeds.turnsByTopic[localTopicId] = cleanPrompt
          ? [
              {
                id: `msg_${localTopicId}_u1`,
                jobKey: `job_${localTopicId}_1`,
                jobId: `${6000 + num}`,
                topicId: localTopicId,
                role: 'owner',
                track: 0,
                status: 'done',
                text: cleanPrompt,
                createdAt: now,
                startedAt: now,
              },
              {
                id: `msg_${localTopicId}_a1`,
                jobKey: `job_${localTopicId}_1`,
                jobId: `${6000 + num}`,
                topicId: localTopicId,
                role: 'agent',
                track: 0,
                status: 'running',
                replyQuote: {
                  speaker: 'owner',
                  timeLabel: '刚刚',
                  excerpt: truncateByCodePoints(cleanPrompt, 24).text,
                },
                text: '',
                createdAt: now,
                startedAt: now,
                liveState: {
                  stage: 'waiting_model',
                  stage_since: now,
                  started_at: now,
                  last_activity_at: now,
                  quiet_warn_seconds: 180,
                  auto_stop_seconds: 600,
                },
                steps: [],
              },
            ]
          : [];
        this.seeds.topicExtras[localTopicId] = {
          topicId: localTopicId,
          canBranch: true,
          idleSinceSec: now,
          steps: [],
          pendingBranchNotes: [],
        };
        return { ...cur, result: { topic_id: localTopicId, number: num } };
      },
      { scopes: [`turns:${localTopicId}`, `extra:${localTopicId}`] },
    );

    const serverTopicId =
      res.result && typeof res.result.topic_id === 'string' && res.result.topic_id.trim()
        ? res.result.topic_id.trim()
        : null;
    if (!this.mockOnly) {
      if (!serverTopicId) {
        throw new Error('服务端未返回新话题标识');
      }
      return serverTopicId;
    }
    return serverTopicId ?? localTopicId;
  }

  async togglePin(topicId: string, pinned: boolean, at?: number): Promise<void> {
    const now = this.nowSec();
    const expectRev = this.resolveExpectRev('topic', topicId);
    const validAt =
      typeof at === 'number' && Number.isFinite(at) && at > 0 ? at : undefined;
    await this.runOp(
      {
        kind: 'topic_pin',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { pinned, ...(pinned && validAt !== undefined ? { at: validAt } : {}) },
      },
      () =>
        this.applyLocalDelta('topic', topicId, 'upsert', {
          pinned_at: pinned ? (validAt ?? now) : null,
        }),
      {
        onAfterAck: () => {
          if (!this.store.getRawEntity('topic', topicId)) {
            this.patchColdTopicCache(topicId, { pinned_at: pinned ? (validAt ?? now) : null });
          }
        },
      },
    );
  }

  async setTopicRead(topicId: string, unread: boolean): Promise<void> {
    const expectRev = this.resolveExpectRev('topic', topicId);
    await this.runOp(
      {
        kind: unread ? 'mark_unseen' : 'seen',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: {},
      },
      () =>
        this.applyLocalDelta('topic', topicId, 'upsert', {
          unread,
        }),
      {
        onAfterAck: () => {
          if (!this.store.getRawEntity('topic', topicId)) {
            this.patchColdTopicCache(topicId, { unread });
          }
        },
      },
    );
  }

  async setTopicDesk(
    topicId: string,
    inDesk: boolean,
    closedBy: 'owner' | 'auto' = 'owner',
  ): Promise<void> {
    const now = this.nowSec();
    const expectRev =
      this.resolveExpectRev('topic_desk', topicId) ?? this.resolveExpectRev('topic', topicId);
    await this.runOp(
      {
        kind: 'topic_desk',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { state: inDesk ? 'open' : 'closed' },
      },
      () => {
        const extra = this.ensureTopicExtra(topicId);
        extra.deskClosedBy = inDesk ? undefined : closedBy;
        return this.applyLocalDelta('topic_desk', topicId, 'upsert', {
          topic_id: topicId,
          in_desk: inDesk,
          closed: !inDesk,
          updated_at: now,
        });
      },
      { scopes: [`extra:${topicId}`] },
    );
  }

  async setTopicCustody(
    topicId: string,
    custody: 'owner' | 'lead',
    note?: string,
  ): Promise<void> {
    const now = this.nowSec();
    const cleanNote = note?.trim() ?? '';
    if (cleanNote && custody !== 'lead') {
      throw new Error('仅交回负责人托管时允许附带备注');
    }
    if (cleanNote && codePointLength(cleanNote) > CUSTODY_NOTE_MAX_CHARS) {
      throw new Error(`交回备注不能超过 ${CUSTODY_NOTE_MAX_CHARS} 字`);
    }
    const expectRev = this.resolveExpectRev('topic', topicId);
    const wireCustody = custody === 'owner' ? 'owner_driven' : 'delegated';
    await this.runOp(
      {
        kind: 'topic_custody',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: {
          custody: wireCustody,
          ...(custody === 'lead' && cleanNote ? { note: cleanNote } : {}),
        },
      },
      () => {
        const c1 = this.applyLocalDelta('topic', topicId, 'upsert', {
          custody,
          updated_at: now,
        });
        this.applyLocalDelta('topic_desk', topicId, 'upsert', {
          topic_id: topicId,
          custody,
          in_desk: custody === 'owner',
          closed: false,
          updated_at: now,
        });
        return c1;
      },
      {
        onAfterAck: () => {
          if (!this.store.getRawEntity('topic', topicId)) {
            this.patchColdTopicCache(topicId, { custody, updated_at: now });
          }
        },
      },
    );
  }

  async renameTopic(topicId: string, title: string): Promise<void> {
    const clean = title.trim().replace(/\s+/gu, ' ');
    if (codePointLength(clean) > TOPIC_TITLE_MAX_CHARS) {
      throw new Error(`话题标题不能超过 ${TOPIC_TITLE_MAX_CHARS} 字`);
    }
    const expectRev = this.resolveExpectRev('topic', topicId);
    await this.runOp(
      {
        kind: 'topic_rename',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { title: clean },
      },
      () => this.applyLocalDelta('topic', topicId, 'upsert', { title: clean }),
      {
        onAfterAck: () => {
          if (!this.store.getRawEntity('topic', topicId)) {
            this.patchColdTopicCache(topicId, { title: clean });
          }
        },
      },
    );
  }

  async moveTopicToProject(topicId: string, projectId: string | null): Promise<void> {
    const expectRev = this.resolveExpectRev('topic', topicId);
    await this.runOp(
      {
        kind: 'topic_move',
        target: { topic_id: topicId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { project_key: projectId ?? null },
      },
      () => this.applyLocalDelta('topic', topicId, 'upsert', { project_id: projectId }),
      {
        onAfterAck: () => {
          if (!this.store.getRawEntity('topic', topicId)) {
            this.patchColdTopicCache(topicId, { project_id: projectId });
          }
        },
      },
    );
  }

  /** 定向按正整数 target_job_id 停止指定运行任务（带防重入锁与 30 分钟可续窗口记录）。 */
  async stopRunByJobId(topicId: string, jobId?: string | null, jobKey?: string): Promise<void> {
    const lockKey = jobId || jobKey || topicId;
    if (this.stoppingKeys.has(lockKey)) return;
    this.stoppingKeys.add(lockKey);
    this.notifyScopes(['stopping']);

    try {
      const now = this.nowSec();
      const matchedTurn = this.store
        .getActiveRunIds()
        .map((id) => this.store.getEntity('turn', id))
        .find(
          (run): run is TurnEntity =>
            Boolean(
              run &&
                ((jobKey && run.job_key === jobKey) ||
                  (jobId && (run.id === jobId || this.resolveTurnJobId(run) === jobId))),
            ),
        );
      const numericJobId =
        parsePositiveJobId(jobId) ??
        (matchedTurn ? parsePositiveJobId(this.resolveTurnJobId(matchedTurn)) : null);
      const reqTarget = this.resolveRequiredTopicTarget(topicId, {
        matchedTurn,
        actionLabel: '停止运行',
      });

      const payload: Record<string, unknown> = {};
      if (numericJobId) payload.target_job_id = numericJobId;

      await this.runOp(
        {
          kind: 'stop',
          target: reqTarget.target,
          ...(reqTarget.expectRev !== undefined ? { expect_rev: reqTarget.expectRev } : {}),
          payload,
        },
        () => {
          // 1) 仅停命中的管家运行项并记录 30 分钟可续窗口
          for (const tr of this.seeds.butlerTracks) {
            if (
              (numericJobId && tr.jobId === numericJobId) ||
              (jobKey && tr.jobKey === jobKey)
            ) {
              tr.status = 'stopped';
              tr.resumableUntil = now + BUTLER_TRACK_RESUMABLE_SEC;
              tr.liveState = { ...tr.liveState, stage: 'settling', stage_since: now };
            }
          }
          // 2) 仅停命中的对话轮
          const list = this.seeds.turnsByTopic[topicId];
          if (list) {
            for (const turn of list) {
              if (
                (numericJobId && turn.jobId === numericJobId) ||
                (jobKey && turn.jobKey === jobKey)
              ) {
                turn.status = 'cancelled';
                turn.liveState = null;
              }
            }
          }
          // 3) 仅更新命中的 EntityStore turn 行
          if (matchedTurn) {
            return this.applyLocalDelta('turn', matchedTurn.id, 'upsert', {
              status: 'cancelled',
              finished_at: now,
              live_state: null,
            });
          }
          return this.currentCursor();
        },
        {
          scopes: [`turns:${topicId}`, 'butler:tracks'],
          onAfterAck: () => {
            if (
              !this.mockOnly &&
              isButlerTopicId(topicId, this.getButlerTopicId()) &&
              matchedTurn &&
              matchedTurn.track >= 1
            ) {
              const live = matchedTurn.live_state ?? {
                stage: 'settling' as const,
                stage_since: now,
                started_at: matchedTurn.started_at,
              };
              this.resumableButlerTracks.set(matchedTurn.job_key, {
                track: matchedTurn.track,
                trackSeq: matchedTurn.track,
                jobId: numericJobId ?? '',
                jobKey: matchedTurn.job_key,
                label: `并行事项 ${matchedTurn.track}`,
                summary: live.label || `并行事项 ${matchedTurn.track}`,
                status: 'resumable',
                startedAt: matchedTurn.started_at,
                resumableUntil: now + BUTLER_TRACK_RESUMABLE_SEC,
                turnId: matchedTurn.id,
                liveState: live,
              });
              this.notifyScopes(['butler:tracks']);
            }
          },
        },
      );
    } finally {
      this.stoppingKeys.delete(lockKey);
      this.notifyScopes(['stopping']);
    }
  }

  async sendMessage(
    topicId: string,
    text: string,
    opts?: { switchToOwner?: boolean; delivery?: 'steer' | 'queue' },
  ): Promise<void> {
    const clean = text.trim();
    if (!clean) return;
    if (codePointLength(clean) > SAY_TEXT_MAX_CHARS) {
      throw new Error(`消息正文不能超过 ${SAY_TEXT_MAX_CHARS} 字`);
    }
    const now = this.nowSec();
    const scopeInfo = this.resolveScopeTargetAndRev(topicId);
    const payload: Record<string, unknown> = { text: clean };
    if (scopeInfo.targetRoom) payload.target_room = scopeInfo.targetRoom;
    if (opts?.delivery) payload.delivery = opts.delivery;

    await this.runOp(
      {
        kind: 'say',
        target: scopeInfo.target,
        ...(scopeInfo.expectRev !== undefined ? { expect_rev: scopeInfo.expectRev } : {}),
        payload,
      },
      () => {
        const turns = this.seeds.turnsByTopic[topicId] ?? [];
        const newJobNum = 7000 + this.nextLocalId++;
        const jobKey = `job_${topicId}_${newJobNum}`;
        const extra = this.seeds.topicExtras[topicId];
        const attachedNoteCount = extra?.pendingBranchNotes.length ?? 0;

        turns.push({
          id: `u_${newJobNum}`,
          jobKey,
          jobId: String(newJobNum),
          topicId,
          role: 'owner',
          track: 0,
          status: 'done',
          text:
            attachedNoteCount > 0
              ? `${clean}\n（已自动附带 ${attachedNoteCount} 条共创背景）`
              : clean,
          createdAt: now,
          startedAt: now,
        });
        turns.push({
          id: `a_${newJobNum}`,
          jobKey,
          jobId: String(newJobNum),
          topicId,
          role: 'agent',
          track: 0,
          status: 'done',
          replyQuote: {
            speaker: 'owner',
            timeLabel: '刚刚',
            excerpt: truncateByCodePoints(clean, 24).text,
          },
          text: `收到，已按你的要求「${truncateByCodePoints(clean, 40).text}」记录并推进。`,
          createdAt: now + 1,
          startedAt: now,
        });
        this.seeds.turnsByTopic[topicId] = [...turns];
        if (extra && attachedNoteCount > 0) {
          extra.pendingBranchNotes = [];
        }

        if (isButlerTopicId(topicId, this.getButlerTopicId()) || topicId.startsWith('project:')) {
          return this.currentCursor();
        }
        const existingTopic = this.store.getEntity('topic', topicId);
        if (existingTopic) {
          const nextCustody = opts?.switchToOwner ? 'owner' : existingTopic.custody;
          const cur = this.applyLocalDelta('topic', topicId, 'upsert', {
            custody: nextCustody,
            updated_at: now,
            unread: false,
          });
          this.applyLocalDelta('topic_desk', topicId, 'upsert', {
            topic_id: topicId,
            in_desk: true,
            closed: false,
            custody: nextCustody,
            updated_at: now,
          });
          return cur;
        }
        return this.currentCursor();
      },
      { scopes: [`turns:${topicId}`, `extra:${topicId}`] },
    );
  }

  /** 提交问题卡回答：严格传 QuestionEntity.token 与 answers（选项原文 label）或 note。 */
  async answerQuestion(
    questionId: string,
    optionIdOrLabel: string,
    note?: string,
  ): Promise<void> {
    const now = this.nowSec();
    const detail = this.getQuestionDetail(questionId);
    const qEntity = this.store.getEntity('question', questionId) as QuestionEntity | undefined;
    const token = qEntity?.token?.trim() || detail?.token?.trim() || '';
    if (!token) {
      throw new Error('缺少问题卡确认凭据（token），无法提交回答');
    }
    const cleanNote = note?.trim() ?? '';
    const matchedOpt = detail?.options.find(
      (o) => o.id === optionIdOrLabel || o.label === optionIdOrLabel,
    );
    const answerValue = matchedOpt?.label || optionIdOrLabel.trim();
    if (!answerValue && !cleanNote) {
      throw new Error('请先选择一项决定或填写补充说明');
    }

    const qTopicId = qEntity?.topic_id ?? detail?.topicId ?? null;
    const expectRev =
      this.resolveExpectRev('question', questionId) ?? this.resolveExpectRev('topic', qTopicId);
    // 严格按后端 answers.py 键顺序（子题 id -> 子题正文 -> header -> 标题）提交，绝不误用问题卡 ID；去除冗余 project_id
    const answerKey = (
      detail?.subQuestionKey ||
      detail?.title ||
      qEntity?.title ||
      questionId
    ).trim();
    const hasOptions = Boolean(detail && detail.options.length > 0);
    const payload: Record<string, unknown> = { token };
    if (answerValue) {
      payload.answers = { [answerKey]: answerValue };
      if (cleanNote) {
        payload.note = cleanNote;
      }
    } else if (!hasOptions && cleanNote) {
      // 无选项自由文本问题卡：对齐后端 answers.py:575-603，回答正文写入 payload.answers[answerKey]，避免仅传 note 被判跳过不答
      payload.answers = { [answerKey]: cleanNote };
    } else if (cleanNote) {
      payload.note = cleanNote;
    }

    await this.runOp(
      {
        kind: 'answer',
        target: qTopicId ? { topic_id: qTopicId } : {},
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload,
      },
      () => {
        if (detail) {
          detail.answeredOptionId = matchedOpt?.id ?? answerValue;
          detail.answeredNote = cleanNote || undefined;
          detail.answeredAt = now;
        }
        if (qEntity) {
          const cur = this.applyLocalDelta('question', questionId, 'upsert', {
            status: 'answered',
          });
          if (qEntity.project_id) {
            const proj = this.store.getEntity('project', qEntity.project_id);
            if (proj) {
              this.applyLocalDelta('project', proj.id, 'upsert', {
                pending_count: Math.max(0, proj.pending_count - 1),
                tone: proj.running_count > 0 ? 'running' : 'idle',
              });
            }
          }
          return cur;
        }
        return this.currentCursor();
      },
      { scopes: [`question:${questionId}`] },
    );
  }

  /** 编辑或撤回管家排队消息：编辑走 queue_edit { job_id, text }，撤回走 stop { job_id }。 */
  async editButlerQueueItem(itemId: string, nextText: string | null): Promise<void> {
    const queueList = this.getButlerQueued();
    const matched = queueList.find((item) => item.id === itemId || item.jobId === itemId);
    if (!matched && (this.mockOnly || this.demoLoaded)) {
      throw new Error('该排队消息已被消费或撤回，无法继续操作');
    }
    const numericJobId = parsePositiveJobId(matched?.jobId ?? itemId);
    if (!numericJobId) {
      throw new Error('排队消息缺少有效的正整数任务编号（job_id）');
    }

    const matchedTurn = matched?.id ? this.store.getEntity('turn', matched.id) : undefined;
    const reqTarget = this.resolveRequiredTopicTarget('butler', {
      matchedTurn,
      actionLabel: nextText === null ? '撤回排队消息' : '修改排队消息',
    });
    const expectRev = matched?.rev ?? reqTarget.expectRev;

    if (nextText === null) {
      await this.runOp(
        {
          kind: 'stop',
          target: reqTarget.target,
          ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
          payload: { job_id: numericJobId },
        },
        () => {
          this.seeds.butlerQueued = this.seeds.butlerQueued
            .filter((item) => item.id !== matched?.id && item.jobId !== numericJobId)
            .map((item, idx) => ({ ...item, order: idx + 1 }));
          return this.currentCursor();
        },
        { scopes: ['butler:queued'] },
      );
      return;
    }

    const clean = nextText.trim();
    if (!clean) {
      throw new Error('排队消息内容不能为空');
    }
    if (codePointLength(clean) > SAY_TEXT_MAX_CHARS) {
      throw new Error(`排队消息不能超过 ${SAY_TEXT_MAX_CHARS} 字`);
    }

    await this.runOp(
      {
        kind: 'queue_edit',
        target: reqTarget.target,
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { job_id: numericJobId, text: clean },
      },
      () => {
        this.seeds.butlerQueued = this.seeds.butlerQueued.map((item) =>
          item.id === matched?.id || item.jobId === numericJobId
            ? { ...item, text: clean }
            : item,
        );
        return this.currentCursor();
      },
      { scopes: ['butler:queued'] },
    );
  }

  // ── 分组与专项全生命周期（50 活跃专项单入口校验 + 解散硬拦截） ────────────────

  async createGroup(input: {
    title: string;
    avatarColor: string;
    avatarIcon: string;
    avatar?: string;
    topicIds: readonly string[];
  }): Promise<string> {
    const cleanTitle = input.title.trim().replace(/\s+/gu, ' ');
    if (!cleanTitle) throw new Error('请输入分组名称');
    if (codePointLength(cleanTitle) > GROUP_TITLE_MAX_CHARS) {
      throw new Error(`分组名称不能超过 ${GROUP_TITLE_MAX_CHARS} 字`);
    }
    if (input.topicIds.length > GROUP_CREATE_TOPICS_MAX) {
      throw new Error(`新建分组一次最多装入 ${GROUP_CREATE_TOPICS_MAX} 个话题`);
    }
    const now = this.nowSec();
    const localId = `g_${this.nextLocalId++}`;
    const payload: Record<string, unknown> = {
      action: 'group_create',
      name: cleanTitle,
      avatar: input.avatar?.trim() || mapGroupColorToAvatarName(input.avatarColor),
    };
    if (input.topicIds.length > 0) {
      payload.topic_keys = [...input.topicIds];
    }

    const res = await this.runOp(
      {
        kind: 'group_op',
        target: {},
        payload,
      },
      () => {
        const cur = this.applyLocalDelta('project', localId, 'upsert', {
          id: localId,
          title: cleanTitle,
          mode: 'group',
          status: 'active',
          tone: 'idle',
          pending_count: 0,
          running_count: 0,
          updated_at: now,
        });
        for (const tid of input.topicIds) {
          this.applyLocalDelta('topic', tid, 'upsert', { project_id: localId });
        }
        this.seeds.projectsById[localId] = {
          projectId: localId,
          avatarColor: input.avatarColor,
          avatarIcon: input.avatarIcon,
          background: '手动建立的纯归类分组，不启用负责人、不额外消耗模型，话题不会 3 天自动沉降。',
          goal: '按主题整理关联话题，随时可一键开启负责人转为专项。',
          doneGoals: 0,
          totalGoals: Math.max(1, input.topicIds.length),
          actions: [],
          railTopicNumbers: [],
          deliverables: [],
          dispatchCluster: [],
          autoHandledNotes: [],
          tokenBreakdown: [],
        };
        return { ...cur, result: { project_id: localId } };
      },
      { scopes: [`project:${localId}`] },
    );

    const serverProjectId =
      res.result && typeof res.result.project_id === 'string' && res.result.project_id.trim()
        ? res.result.project_id.trim()
        : null;
    if (!this.mockOnly) {
      if (!serverProjectId) {
        throw new Error('服务端未返回新建分组标识');
      }
      return serverProjectId;
    }
    return serverProjectId ?? localId;
  }

  /** 直接创建带负责人的活跃专项（统一 40 字上限校验；分步建组失败时明确提示已建分组便于继续开启）。 */
  async createProject(input: { title: string; goal?: string; topicIds?: readonly string[] }): Promise<string> {
    this.assertActiveProjectCap();
    const cleanTitle = input.title.trim().replace(/\s+/gu, ' ');
    if (!cleanTitle) throw new Error('请输入专项名称');
    if (codePointLength(cleanTitle) > GROUP_TITLE_MAX_CHARS) {
      throw new Error(`专项名称不能超过 ${GROUP_TITLE_MAX_CHARS} 字`);
    }
    const groupId = await this.createGroup({
      title: cleanTitle,
      avatarColor: '#0F766E',
      avatarIcon: 'compass',
      topicIds: input.topicIds ?? [],
    });
    try {
      await this.upgradeGroupToProject(groupId, 'silent', { goal: input.goal });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      throw new Error(`分组已建好，但开启负责人失败，可进入该分组后继续开启：${msg}`);
    }
    return groupId;
  }

  /** 恢复已暂停/收起的专项（校验状态门控与 50 活跃专项单入口上限）。 */
  async restoreProject(projectId: string): Promise<void> {
    const proj = this.store.getEntity('project', projectId) as ProjectEntity | undefined;
    if (proj && proj.status === 'active') {
      throw new Error('该专项当前已是活跃状态，无需重复恢复');
    }
    this.assertActiveProjectCap(projectId);
    const expectRev = this.resolveExpectRev('project', projectId);
    await this.runOp(
      {
        kind: 'project_lifecycle',
        target: { project_id: projectId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { action: 'reopen' },
      },
      () =>
        this.applyLocalDelta('project', projectId, 'upsert', {
          status: 'active',
          updated_at: this.nowSec(),
        }),
      { scopes: [`project:${projectId}`] },
    );
  }

  async upgradeGroupToProject(
    projectId: string,
    mode: 'silent' | 'tidy_now' = 'silent',
    opts?: { goal?: string; delegateMembers?: boolean },
  ): Promise<void> {
    this.assertActiveProjectCap(projectId);
    const expectRev = this.resolveExpectRev('project', projectId);
    const payload: Record<string, unknown> = {
      action: 'group_upgrade',
      wake: mode === 'tidy_now',
    };
    if (opts?.goal?.trim()) {
      payload.goal = opts.goal.trim();
    }
    if (opts?.delegateMembers !== undefined) {
      payload.delegate_members = opts.delegateMembers;
    }
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload,
      },
      () =>
        this.applyLocalDelta('project', projectId, 'upsert', {
          mode: 'project',
          status: 'active',
          lead_attention:
            mode === 'tidy_now'
              ? '负责人已就绪并开始整理组内话题'
              : '负责人已静默就绪（开启时不消耗模型）',
          updated_at: this.nowSec(),
        }),
      { scopes: [`project:${projectId}`] },
    );
  }

  /** 降为手动分组：随时可一键开启负责人转回，同步把组内托管话题转为我在手并清理孤儿待决计数。 */
  async downgradeProjectToGroup(projectId: string): Promise<void> {
    const now = this.nowSec();
    const expectRev = this.resolveExpectRev('project', projectId);
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { action: 'group_downgrade' },
      },
      () => {
        const childIds = this.store.getProjectTopicIds(projectId);
        for (const tid of childIds) {
          const t = this.store.getEntity('topic', tid);
          if (t?.custody === 'lead') {
            this.applyLocalDelta('topic', tid, 'upsert', { custody: 'owner', updated_at: now });
            this.applyLocalDelta('topic_desk', tid, 'upsert', {
              topic_id: tid,
              in_desk: true,
              custody: 'owner',
              closed: false,
              updated_at: now,
            });
          }
        }
        // 清理属于该专项的未决问题卡，避免 pending_count=0 与实表不一致
        for (const qid of this.store.getPendingQuestionIds()) {
          const q = this.store.getEntity('question', qid);
          if (q && q.project_id === projectId) {
            this.applyLocalDelta('question', qid, 'upsert', { status: 'cancelled' });
          }
        }
        return this.applyLocalDelta('project', projectId, 'upsert', {
          mode: 'group',
          lead_attention: null,
          pending_count: 0,
          updated_at: now,
        });
      },
      { scopes: [`project:${projectId}`] },
    );
  }

  /** 解散手动分组：硬拦截 mode !== 'group'，绝不删任何话题与对话，同步更新在手状态并关闭死标签页。 */
  async dissolveGroup(projectId: string): Promise<void> {
    const proj = this.store.getEntity('project', projectId) as ProjectEntity | undefined;
    if (!proj) {
      throw new Error('找不到要解散的分组');
    }
    if (proj.mode !== 'group') {
      throw new Error('带负责人的专项不能直接解散，请先降为分组后再解散');
    }
    const now = this.nowSec();
    const expectRev = this.resolveExpectRev('project', projectId);
    await this.runOp(
      {
        kind: 'group_op',
        target: { project_id: projectId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { action: 'group_dissolve' },
      },
      () => {
        const childIds = this.store.getProjectTopicIds(projectId);
        for (const tid of childIds) {
          const prevDesk = this.store.getEntity('topic_desk', tid);
          const keepClosed = Boolean(prevDesk?.closed);
          this.applyLocalDelta('topic', tid, 'upsert', {
            project_id: null,
            custody: 'owner',
            updated_at: now,
          });
          this.applyLocalDelta('topic_desk', tid, 'upsert', {
            topic_id: tid,
            in_desk: !keepClosed,
            custody: 'owner',
            closed: keepClosed,
            updated_at: now,
          });
        }
        delete this.seeds.projectsById[projectId];
        return this.applyLocalDelta('project', projectId, 'delete');
      },
      {
        scopes: [`project:${projectId}`],
        onAfterAck: () => {
          this.store.closeWorkTab(`project:${projectId}`);
        },
      },
    );
  }

  async renameProject(projectId: string, title: string): Promise<void> {
    const clean = title.trim().replace(/\s+/gu, ' ');
    if (!clean) throw new Error('请输入专项或分组名称');
    if (codePointLength(clean) > PROJECT_TITLE_MAX_CHARS) {
      throw new Error(`名称不能超过 ${PROJECT_TITLE_MAX_CHARS} 字`);
    }
    const expectRev = this.resolveExpectRev('project', projectId);
    await this.runOp(
      {
        kind: 'project_update',
        target: { project_id: projectId },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { action: 'project_rename', title: clean },
      },
      () => this.applyLocalDelta('project', projectId, 'upsert', { title: clean }),
      { scopes: [`project:${projectId}`] },
    );
  }

  // ── 静默共创三件套（未建好不发后端 + 已合并/已舍弃终态写锁 + 4000/300 码点校验） ──

  openOrCreateBranch(originTopicId: string, excerpt?: string): BranchSessionDetail {
    const existing = this.getBranchForOrigin(originTopicId);
    // 绝不覆写或复活已合并、已舍弃的终态共创记录
    if (
      existing &&
      (existing.state === 'exploring' ||
        existing.state === 'discarded' ||
        existing.state === 'merged')
    ) {
      if (existing.state === 'exploring' && excerpt && !existing.excerpt) {
        existing.excerpt = truncateByCodePoints(excerpt, BRANCH_EXCERPT_MAX).text;
        this.notifyScopes([`branch:${originTopicId}`]);
      }
      return existing;
    }
    const topic = this.store.getEntity('topic', originTopicId) ?? this.remoteTopicById.get(originTopicId);
    const now = this.nowSec();
    const rawExcerpt = excerpt ?? topic?.summary ?? '';
    const created: BranchSessionDetail = {
      id: `branch_${originTopicId}_${this.nextLocalId++}`,
      originTopicId,
      originNumber: topic?.number ?? null,
      originTitle: topic?.title ?? '原话题',
      state: 'exploring',
      quiet: true,
      persisted: this.mockOnly,
      excerpt: truncateByCodePoints(rawExcerpt, BRANCH_EXCERPT_MAX).text,
      createdAt: now,
      updatedAt: now,
      turns: [],
    };
    this.seeds.branchesByOrigin[originTopicId] = created;
    this.notifyScopes([`branch:${originTopicId}`]);
    return created;
  }

  async sendBranchMessage(originTopicId: string, text: string): Promise<void> {
    const clean = text.trim();
    if (!clean) return;
    if (codePointLength(clean) > SAY_TEXT_MAX_CHARS) {
      throw new Error(`消息正文不能超过 ${SAY_TEXT_MAX_CHARS} 字`);
    }
    const existing = this.getBranchForOrigin(originTopicId);
    if (existing?.state === 'discarded') {
      throw new Error('该静默共创已舍弃，不能继续发送消息');
    }
    if (existing?.state === 'merged') {
      throw new Error('该静默共创已并回原话题，不能继续发送消息');
    }
    const branch = existing ?? this.openOrCreateBranch(originTopicId);
    const now = this.nowSec();

    // 在线模式首次发消息经真实 launch(from_topic, excerpt) 创建服务端共创话题，严禁向伪造 ID 发 say
    if (!this.mockOnly && !branch.persisted) {
      const serverBranchId = await this.launchTopic({
        title: `共创：${branch.originTitle}`,
        prompt: clean,
        fromTopic: originTopicId,
        excerpt: branch.excerpt,
      });
      branch.id = serverBranchId;
      branch.persisted = true;
      branch.updatedAt = now;
      this.writePersistedBranchState(branch);
      this.notifyScopes([`branch:${originTopicId}`, `turns:${serverBranchId}`]);
      void this.loadTopicTurns(serverBranchId);
      return;
    }

    const expectRev =
      this.resolveExpectRev('topic', branch.id) ?? this.resolveExpectRev('topic', originTopicId);
    await this.runOp(
      {
        kind: 'say',
        target: { topic_id: branch.id },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { text: clean },
      },
      () => {
        const idx = this.nextLocalId++;
        branch.turns = [
          ...branch.turns,
          {
            id: `bu_${idx}`,
            jobKey: `job_br_${idx}`,
            jobId: String(8000 + idx),
            topicId: branch.id,
            role: 'owner',
            track: 0,
            status: 'done',
            text: clean,
            createdAt: now,
            startedAt: now,
          },
          {
            id: `ba_${idx}`,
            jobKey: `job_br_${idx}`,
            jobId: String(8000 + idx),
            topicId: branch.id,
            role: 'agent',
            track: 0,
            status: 'done',
            replyQuote: {
              speaker: 'owner',
              timeLabel: '刚刚',
              excerpt: truncateByCodePoints(clean, 24).text,
            },
            text: `已在静默共创中推演「${truncateByCodePoints(clean, 48).text}」：结论不会打扰飞书与原话题，确认满意后点下方「提炼并回」即可带回原话题。`,
            createdAt: now + 1,
            startedAt: now,
          },
        ];
        branch.updatedAt = now + 1;
        return this.currentCursor();
      },
      {
        scopes: [`branch:${originTopicId}`, `turns:${branch.id}`],
        onAfterAck: () => {
          if (!this.mockOnly && branch.persisted) {
            void this.loadTopicTurns(branch.id);
          }
        },
      },
    );
  }

  async distillBranch(
    originTopicId: string,
    opts?: { jobId?: number; seq?: number },
  ): Promise<{ text: string; fallback: boolean; rounds: number }> {
    const branch = this.getBranchForOrigin(originTopicId);
    if (!branch) {
      throw new Error('请先打开静默共创并发出一轮讨论后再提炼');
    }
    if (branch.state === 'discarded') {
      throw new Error('已舍弃的静默共创不支持提炼');
    }
    if (branch.state === 'merged') {
      throw new Error('已并回原话题的静默共创不支持重复提炼');
    }
    if (!this.mockOnly && !branch.persisted) {
      throw new Error('请先在静默共创里发出至少一轮讨论，待后端建好共创话题后再提炼并回');
    }
    const expectRev =
      this.resolveExpectRev('topic', branch.id) ?? this.resolveExpectRev('topic', originTopicId);
    const payload: Record<string, unknown> = {};
    if (opts?.jobId !== undefined && Number.isSafeInteger(opts.jobId) && opts.jobId > 0) {
      payload.job_id = opts.jobId;
    }
    if (opts?.seq !== undefined && Number.isSafeInteger(opts.seq) && opts.seq > 0) {
      payload.seq = opts.seq;
    }

    const res = await this.runOp(
      {
        kind: 'branch_distill',
        target: { topic_id: branch.id },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload,
      },
      () => {
        const lines = branch.turns
          .filter((t) => t.role === 'agent')
          .map((t) => t.text.trim())
          .filter(Boolean);
        const text =
          lines.length > 0
            ? `共创提炼结论（来自静默共创）：\n${lines[lines.length - 1]}`
            : `共创提炼结论：围绕「${branch.originTitle}」完成边界核对，建议先按当前最小改动方案推进。`;
        return {
          ...this.currentCursor(),
          result: {
            ok: true,
            text,
            fallback: false,
            rounds: Math.max(1, Math.ceil(branch.turns.length / 2)),
          },
        };
      },
      { scopes: [`branch:${originTopicId}`] },
    );
    const result = res.result ?? {};
    return {
      text: typeof result.text === 'string' ? result.text : '',
      fallback: Boolean(result.fallback),
      rounds: typeof result.rounds === 'number' ? result.rounds : 1,
    };
  }

  async mergeBranch(
    originTopicId: string,
    text: string,
    mode: 'next_turn' | 'immediate',
  ): Promise<void> {
    const check = validateMergeText(text);
    if (!check.ok) {
      throw new Error(check.error ?? '并回内容校验未通过');
    }
    const clean = text.trim();
    const branch = this.getBranchForOrigin(originTopicId);
    if (!branch) {
      throw new Error('请先打开静默共创并发出一轮讨论后再并回');
    }
    if (branch.state === 'discarded') {
      throw new Error('已舍弃的静默共创不能并回');
    }
    if (branch.state === 'merged') {
      throw new Error('该静默共创已并回原话题，不能重复并回');
    }
    if (!this.mockOnly && !branch.persisted) {
      throw new Error('请先在静默共创里发出至少一轮讨论，待后端建好共创话题后再并回原话题');
    }
    const now = this.nowSec();
    const expectRev =
      this.resolveExpectRev('topic', branch.id) ?? this.resolveExpectRev('topic', originTopicId);
    // 后端 web_branch.py 要求 target.topic_id 为共创分支话题 ID，payload 仅 { text, mode }
    await this.runOp(
      {
        kind: 'branch_merge',
        target: { topic_id: branch.id },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: { text: clean, mode },
      },
      () => {
        branch.state = 'merged';
        branch.mergedAt = now;
        branch.mergeMode = mode;
        branch.updatedAt = now;

        const extra = this.ensureTopicExtra(originTopicId);
        if (mode === 'next_turn') {
          extra.pendingBranchNotes = [
            ...extra.pendingBranchNotes,
            {
              id: `pbn_${this.nextLocalId++}`,
              kind: 'merge',
              sourceTopicId: branch.id,
              sourceNumber: branch.originNumber,
              sourceTitle: `共创：${branch.originTitle}`,
              preview: truncateByCodePoints(clean, 96).text,
              text: clean,
              at: now,
            },
          ];
          return this.currentCursor();
        }
        const turns = this.seeds.turnsByTopic[originTopicId] ?? [];
        const idNum = this.nextLocalId++;
        this.seeds.turnsByTopic[originTopicId] = [
          ...turns,
          {
            id: `bm_${idNum}`,
            jobKey: `job_bm_${idNum}`,
            jobId: String(8500 + idNum),
            topicId: originTopicId,
            role: 'owner',
            track: 0,
            status: 'done',
            text: `【共创结论立即继续】\n${clean}`,
            createdAt: now,
            startedAt: now,
          },
        ];
        return this.applyLocalDelta('topic', originTopicId, 'upsert', { updated_at: now });
      },
      {
        scopes: [`branch:${originTopicId}`, `extra:${originTopicId}`, `turns:${originTopicId}`],
        onAfterAck: () => {
          if (!this.mockOnly) {
            branch.state = 'merged';
            branch.mergedAt = now;
            branch.mergeMode = mode;
            branch.updatedAt = now;
            this.writePersistedBranchState(branch);
            this.notifyScopes([`branch:${originTopicId}`]);
          }
        },
      },
    );
  }

  /**
   * 舍弃静默共创：
   * - 已并回终态不可再改为舍弃；已舍弃终态幂等短路不覆写原原因；
   * - 在线模式下尚未建好后端话题（!persisted）时仅本地清理草稿关闭，绝不发假 branch_* ID 给后端。
   */
  async discardBranch(
    originTopicId: string,
    reason?: string,
  ): Promise<{ localOnly: boolean }> {
    const branch = this.getBranchForOrigin(originTopicId);
    if (!branch) return { localOnly: true };
    if (branch.state === 'merged') {
      throw new Error('已并回原话题的静默共创不能再改为舍弃');
    }
    if (branch.state === 'discarded') {
      return { localOnly: false };
    }

    const rawReason = reason ?? '';
    const check = validateDiscardReason(rawReason);
    if (!check.ok) {
      throw new Error(check.error ?? '不采纳原因超出字数上限');
    }

    // 在线未落盘草稿：直接本地清理并关闭，零后端请求
    if (!this.mockOnly && !branch.persisted) {
      delete this.seeds.branchesByOrigin[originTopicId];
      this.clearPersistedBranchState(originTopicId);
      this.notifyScopes([`branch:${originTopicId}`]);
      return { localOnly: true };
    }

    const cleanReason = rawReason.trim() || undefined;
    const now = this.nowSec();
    const expectRev =
      this.resolveExpectRev('topic', branch.id) ?? this.resolveExpectRev('topic', originTopicId);

    await this.runOp(
      {
        kind: 'branch_discard',
        target: { topic_id: branch.id },
        ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
        payload: cleanReason ? { reason: cleanReason } : {},
      },
      () => {
        branch.state = 'discarded';
        branch.discardReason = cleanReason;
        branch.updatedAt = now;
        if (cleanReason) {
          const extra = this.ensureTopicExtra(originTopicId);
          extra.pendingBranchNotes = [
            ...extra.pendingBranchNotes,
            {
              id: `pbn_d_${this.nextLocalId++}`,
              kind: 'discard_reason',
              sourceTopicId: branch.id,
              sourceNumber: branch.originNumber,
              sourceTitle: `已舍弃共创：${branch.originTitle}`,
              preview: `不采纳原因：${cleanReason}`,
              text: cleanReason,
              at: now,
            },
          ];
        }
        return this.currentCursor();
      },
      {
        scopes: [`branch:${originTopicId}`, `extra:${originTopicId}`],
        onAfterAck: () => {
          if (!this.mockOnly) {
            branch.state = 'discarded';
            branch.discardReason = cleanReason;
            branch.updatedAt = now;
            this.writePersistedBranchState(branch);
            this.notifyScopes([`branch:${originTopicId}`]);
          }
        },
      },
    );
    return { localOnly: false };
  }

  // ── 守候项、模型切换与失败恢复 ─────────────────────────────────────────────

  async cancelWatcher(
    watcherId: string,
    kind: 'bg' | 'revisit',
    opts?: { topicId?: string | null; bgId?: string; setAt?: number },
  ): Promise<void> {
    const lockKey = `watcher:${watcherId}`;
    if (this.stoppingKeys.has(lockKey)) return;
    this.stoppingKeys.add(lockKey);
    this.notifyScopes(['stopping']);

    try {
      const matched = this.getWatchers().find((w) => w.id === watcherId);
      const timerEntity = this.store.getEntity('timer', watcherId);
      const timerExtra = readAsRecord(timerEntity);
      const topicId = opts?.topicId ?? matched?.topicId ?? timerEntity?.topic_id ?? null;
      if (!topicId) {
        throw new Error('缺少守候项归属话题标识（topic_id），无法取消');
      }
      const expectRev =
        this.resolveExpectRev('timer', watcherId) ??
        matched?.rev ??
        this.resolveExpectRev('topic', topicId);

      if (kind === 'bg') {
        const bgId =
          opts?.bgId ??
          matched?.bgId ??
          readTrimmedStr(timerExtra?.bg_id) ??
          readTrimmedStr(timerExtra?.bgId) ??
          (watcherId.startsWith('bg-') ? watcherId : null);
        if (!bgId) {
          throw new Error('缺少服务端后台命令编号（bg_id），暂无法在线停止该后台任务');
        }
        await this.runOp(
          {
            kind: 'bg_stop',
            target: { topic_id: topicId },
            ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
            payload: { bg_id: bgId },
          },
          () => {
            this.seeds.watchers = this.seeds.watchers.filter((w) => w.id !== watcherId);
            return this.currentCursor();
          },
          { scopes: ['watchers'] },
        );
        return;
      }

      // 严禁拿 timerEntity.next_at（计划触发时刻）充当 set_at（预约创建时刻），缺失时必须明确拦截
      const rawSetAt = opts?.setAt ?? matched?.setAt ?? timerExtra?.set_at ?? timerExtra?.setAt;
      const setAt =
        typeof rawSetAt === 'number' && Number.isFinite(rawSetAt) && rawSetAt > 0
          ? rawSetAt
          : null;
      if (setAt === null) {
        throw new Error(
          '缺少服务端预约创建时间戳（set_at），暂无法在线取消该自动回看（不能以计划触发时间 next_at 替代）',
        );
      }
      await this.runOp(
        {
          kind: 'revisit_cancel',
          target: { topic_id: topicId },
          ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
          payload: { set_at: setAt },
        },
        () => {
          this.seeds.watchers = this.seeds.watchers.filter((w) => w.id !== watcherId);
          return this.currentCursor();
        },
        { scopes: ['watchers'] },
      );
    } finally {
      this.stoppingKeys.delete(lockKey);
      this.notifyScopes(['stopping']);
    }
  }

  async revertFailover(scopeKey: string): Promise<void> {
    const health = this.getSessionHealth(scopeKey);
    if (!health?.failover?.active) return;
    const modelKey = health.failover.fromModelKey?.trim();
    if (!modelKey || !modelKey.includes(':')) {
      throw new Error('缺少原模型的目录键（<harness>:<model>），无法切回原模型');
    }
    const effort =
      health.failover.fromEffort?.trim() ||
      health.thinking?.trim() ||
      this.launchPreselect.effort?.trim() ||
      undefined;
    const reqTarget = this.resolveRequiredTopicTarget(scopeKey, { actionLabel: '切回原模型' });
    const payload: Record<string, unknown> = { model: modelKey };
    if (effort) payload.effort = effort;
    await this.runOp(
      {
        kind: 'switch',
        target: reqTarget.target,
        ...(reqTarget.expectRev !== undefined ? { expect_rev: reqTarget.expectRev } : {}),
        payload,
      },
      () => {
        const target = this.seeds.sessionHealthByScope[scopeKey];
        if (target?.failover) {
          target.model = target.failover.fromModel;
          target.failover = { ...target.failover, active: false };
        }
        return this.currentCursor();
      },
      { scopes: [`health:${scopeKey}`] },
    );
  }

  async restoreFollowGlobalConfig(scopeKey: string): Promise<void> {
    // 对齐后端 web_switch.py:388-391：仅专项负责人支持 switch { follow: true }，普通话题禁止触发
    if (!scopeKey.startsWith('project:')) {
      throw new Error('只有专项负责人支持恢复跟随全局配置，普通话题请直接切换模型配置');
    }
    const reqTarget = this.resolveRequiredTopicTarget(scopeKey, {
      actionLabel: '恢复跟随全局配置',
    });
    await this.runOp(
      {
        kind: 'switch',
        target: reqTarget.target,
        ...(reqTarget.expectRev !== undefined ? { expect_rev: reqTarget.expectRev } : {}),
        payload: { follow: true },
      },
      () => {
        const cur = this.seeds.sessionHealthByScope[scopeKey];
        const globalCfg = this.seeds.sessionHealthByScope.global;
        if (cur && globalCfg) {
          this.seeds.sessionHealthByScope[scopeKey] = {
            ...cur,
            harness: globalCfg.harness,
            provider: globalCfg.provider,
            model: globalCfg.model,
            thinking: globalCfg.thinking,
            configScope: 'follow_global',
          };
        }
        return this.currentCursor();
      },
      { scopes: [`health:${scopeKey}`] },
    );
  }

  /** 对接后端真实 recover 写命令（专项/管家走真实 lead_topic_id / butler_topic_id）。 */
  async recoverTurn(
    scopeId: string,
    jobId: string,
    action: RecoverAction = 'retry',
  ): Promise<void> {
    const numericJobId = parsePositiveJobId(jobId);
    if (!numericJobId) {
      throw new Error('缺少有效的任务编号（job_id），无法发起恢复');
    }
    const reqTarget = this.resolveRequiredTopicTarget(scopeId, { actionLabel: '失败恢复重试' });
    await this.runOp(
      {
        kind: 'recover',
        target: reqTarget.target,
        ...(reqTarget.expectRev !== undefined ? { expect_rev: reqTarget.expectRev } : {}),
        payload: { job_id: numericJobId, action },
      },
      () => {
        const list = this.seeds.turnsByTopic[scopeId];
        if (list) {
          for (const t of list) {
            if (t.jobId === numericJobId) {
              t.status = 'running';
              t.failureReason = undefined;
            }
          }
        }
        return this.currentCursor();
      },
      { scopes: [`turns:${scopeId}`] },
    );
  }
}
