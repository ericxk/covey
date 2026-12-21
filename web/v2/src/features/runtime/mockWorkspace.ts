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
  projectTurnEntityToDetail,
} from './onlineDetail';
import { parsePositiveJobId } from './sharedLogic';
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

export const DEFAULT_LAUNCH_MODEL = 'antigravity:gemini-4-neon' as const;
export const DEFAULT_LAUNCH_EFFORT = 'high' as const;
export const SAY_TEXT_MAX_CHARS = 20_000 as const;
export const CUSTODY_NOTE_MAX_CHARS = 500 as const;
export const PROJECT_TITLE_MAX_CHARS = 60 as const;
export const BUTLER_TRACK_RESUMABLE_SEC = 1800 as const;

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
  private readonly inflightLoads = new Map<string, Promise<void>>();
  private unsubCursor: (() => void) | null = null;
  private lastGeneration = '';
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
    this.unsubCursor = this.store.subscribeKey('cursor', () => {
      const nextGen = this.store.getCursorMeta().generation;
      if (nextGen && nextGen !== this.lastGeneration) {
        this.lastGeneration = nextGen;
        this.invalidateRemoteCaches();
      }
    });
  }

  dispose(): void {
    this.unsubCursor?.();
    this.unsubCursor = null;
    this.listeners.clear();
    this.scopeListeners.clear();
    this.inflightLoads.clear();
  }

  isMockOnly(): boolean {
    return this.mockOnly;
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
    this.remoteTurnsByTopic.clear();
    this.remoteProjectById.clear();
    this.remoteQuestionById.clear();
    this.remoteTopicById.clear();
    this.notifyScopes(Array.from(this.scopeListeners.keys()));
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
    const loaded = await this.hubClient.getTopic(topicId, signal);
    if (loaded?.id) {
      this.remoteTopicById.set(loaded.id, loaded);
      this.notifyScopes([`topic:${loaded.id}`]);
      return loaded;
    }
    return null;
  }

  async loadTopicTurns(topicId: string, signal?: AbortSignal): Promise<void> {
    if (this.mockOnly || this.demoLoaded || !this.hubClient?.getTopicTurns) return;
    const loadKey = `turns:${topicId}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) return existing;
    const p = this.hubClient
      .getTopicTurns(topicId, { signal })
      .then((res) => {
        const items = Array.isArray(res?.items) ? res.items : [];
        const mapped = items.map((t) =>
          projectTurnEntityToDetail(t, this.store.getTurnSteps(t.job_key)),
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
    const p = this.hubClient
      .getProject(projectId, signal)
      .then((res) => {
        if (res) {
          this.remoteProjectById.set(projectId, res);
          this.notifyScopes([`project:${projectId}`]);
        }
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
    const p = this.hubClient
      .getQuestion(q.token, signal)
      .then((res) => {
        if (res) {
          this.remoteQuestionById.set(questionId, res);
          this.notifyScopes([`question:${questionId}`]);
        }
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
    for (const t of liveTurns) {
      const projected = projectTurnEntityToDetail(t, this.store.getTurnSteps(t.job_key));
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
    const turns = this.getStoreTurnsForTopic('butler');
    return deriveButlerTracksFromTurns(turns, this.resumableButlerTracks, this.nowSec());
  }

  getButlerQueued(): readonly ButlerQueuedBubble[] {
    if (this.demoLoaded) return this.seeds.butlerQueued;
    const turns = this.getStoreTurnsForTopic('butler');
    return deriveButlerQueuedFromTurns(turns);
  }

  getWatchers(topicId?: string | null): readonly WatcherItem[] {
    if (!this.demoLoaded) return [];
    if (!topicId || topicId === 'global' || topicId === 'butler') {
      return this.seeds.watchers;
    }
    return this.seeds.watchers.filter((w) => !w.topicId || w.topicId === topicId);
  }

  getSessionHealth(scopeKey: string): SessionHealthInfo | null {
    if (!this.demoLoaded) {
      return this.seeds.sessionHealthByScope[scopeKey] ?? null;
    }
    return this.seeds.sessionHealthByScope[scopeKey] ?? this.seeds.sessionHealthByScope.global ?? null;
  }

  getBranchForOrigin(originTopicId: string): BranchSessionDetail | null {
    return this.seeds.branchesByOrigin[originTopicId] ?? null;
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
    return raw && typeof raw.rev === 'number' && Number.isFinite(raw.rev) ? raw.rev : undefined;
  }

  private resolveScopeTargetAndRev(scopeKey: string): {
    target: HubOpTarget;
    targetRoom?: string;
    expectRev?: number;
  } {
    if (scopeKey === 'butler') {
      const butlerTurns = this.getStoreTurnsForTopic('butler');
      const turnRev = butlerTurns[0]?.rev;
      return {
        target: {},
        targetRoom: 'butler',
        expectRev: this.resolveExpectRev('topic', 'butler') ?? turnRev,
      };
    }
    if (scopeKey.startsWith('project:')) {
      const pid = scopeKey.slice('project:'.length);
      return {
        target: { project_id: pid },
        targetRoom: `lead:${pid}`,
        expectRev: this.resolveExpectRev('project', pid),
      };
    }
    return {
      target: { topic_id: scopeKey },
      expectRev: this.resolveExpectRev('topic', scopeKey),
    };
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
    opts?: { patch?: OptimisticPatch; scopes?: readonly string[] },
  ): Promise<HubOpResponse> {
    const adapter = this.createOpAdapter(onMockApply);
    const res = await executeOptimisticOp(
      this.store,
      adapter,
      req,
      opts?.patch ? { patch: opts.patch } : undefined,
    );
    this.notifyScopes(opts?.scopes ?? []);
    return res;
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
    const model = input.model?.trim() || DEFAULT_LAUNCH_MODEL;
    const effort = input.effort?.trim() || DEFAULT_LAUNCH_EFFORT;

    const payload: Record<string, unknown> = {
      text: combinedText,
      model,
      effort,
    };
    if (input.workMode?.trim()) payload.work_mode = input.workMode.trim();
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
      const scopeInfo = this.resolveScopeTargetAndRev(topicId);
      const expectRev = matchedTurn?.rev ?? scopeInfo.expectRev;

      const payload: Record<string, unknown> = {};
      if (numericJobId) payload.target_job_id = numericJobId;

      await this.runOp(
        {
          kind: 'stop',
          target: topicId === 'butler' ? { topic_id: 'butler' } : scopeInfo.target,
          ...(expectRev !== undefined ? { expect_rev: expectRev } : {}),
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
        { scopes: [`turns:${topicId}`, 'butler:tracks'] },
      );

      // 在线模式下也记录已停止管家并行项的 30 分钟可续窗口，方便界面到点自动收起
      if (!this.mockOnly && topicId === 'butler' && matchedTurn && matchedTurn.track >= 1) {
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

        if (topicId === 'butler' || topicId.startsWith('project:')) {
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
    const qProjectId = qEntity?.project_id ?? detail?.projectId ?? null;
    const expectRev =
      this.resolveExpectRev('question', questionId) ?? this.resolveExpectRev('topic', qTopicId);
    const payload: Record<string, unknown> = { token };
    if (answerValue) {
      payload.answers = { [questionId]: answerValue };
    }
    if (cleanNote) {
      payload.note = cleanNote;
    }

    await this.runOp(
      {
        kind: 'answer',
        target: {
          ...(qTopicId ? { topic_id: qTopicId } : {}),
          ...(qProjectId ? { project_id: qProjectId } : {}),
        },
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

    const expectRev =
      matched?.rev ??
      this.resolveExpectRev('turn', matched?.id) ??
      this.resolveExpectRev('topic', 'butler');

    if (nextText === null) {
      await this.runOp(
        {
          kind: 'stop',
          target: { topic_id: 'butler', job_id: numericJobId },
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
        target: { topic_id: 'butler', job_id: numericJobId },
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
    };
    if (input.topicIds.length > 0) {
      payload.topic_keys = [...input.topicIds];
    }
    if (input.avatar?.trim()) {
      payload.avatar = input.avatar.trim();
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

  /** 直接创建带负责人的活跃专项（与分组开启负责人、恢复专项共用 50 上限单入口校验）。 */
  async createProject(input: { title: string; goal?: string; topicIds?: readonly string[] }): Promise<string> {
    this.assertActiveProjectCap();
    const cleanTitle = input.title.trim().replace(/\s+/gu, ' ');
    if (!cleanTitle) throw new Error('请输入专项名称');
    if (codePointLength(cleanTitle) > PROJECT_TITLE_MAX_CHARS) {
      throw new Error(`专项名称不能超过 ${PROJECT_TITLE_MAX_CHARS} 字`);
    }
    const groupId = await this.createGroup({
      title: truncateByCodePoints(cleanTitle, GROUP_TITLE_MAX_CHARS).text,
      avatarColor: '#0F766E',
      avatarIcon: 'compass',
      topicIds: input.topicIds ?? [],
    });
    await this.upgradeGroupToProject(groupId, 'silent', { goal: input.goal });
    return groupId;
  }

  /** 恢复已暂停/收起的专项（与开启负责人、直接创建共用 50 活跃专项单入口上限校验）。 */
  async restoreProject(projectId: string): Promise<void> {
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
          this.applyLocalDelta('topic', tid, 'upsert', {
            project_id: null,
            custody: 'owner',
            updated_at: now,
          });
          this.applyLocalDelta('topic_desk', tid, 'upsert', {
            topic_id: tid,
            in_desk: true,
            custody: 'owner',
            closed: false,
            updated_at: now,
          });
        }
        delete this.seeds.projectsById[projectId];
        return this.applyLocalDelta('project', projectId, 'delete');
      },
      { scopes: [`project:${projectId}`] },
    );
    this.store.closeWorkTab(`project:${projectId}`);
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

  // ── 静默共创三件套（严格守住 discarded 终态写锁 + 4000/300 码点校验 + 对齐后端） ──

  openOrCreateBranch(originTopicId: string, excerpt?: string): BranchSessionDetail {
    const existing = this.seeds.branchesByOrigin[originTopicId];
    // 绝不覆写或复活已舍弃的共创记录
    if (existing && (existing.state === 'exploring' || existing.state === 'discarded')) {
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
    const existing = this.seeds.branchesByOrigin[originTopicId];
    if (existing?.state === 'discarded') {
      throw new Error('该静默共创已舍弃，不能继续发送消息');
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
      this.notifyScopes([`branch:${originTopicId}`]);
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
      { scopes: [`branch:${originTopicId}`] },
    );
  }

  async distillBranch(
    originTopicId: string,
    opts?: { jobId?: number; seq?: number },
  ): Promise<{ text: string; fallback: boolean; rounds: number }> {
    const branch = this.seeds.branchesByOrigin[originTopicId];
    if (!branch || branch.state === 'discarded') {
      throw new Error('已舍弃的静默共创不支持提炼');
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
    const branch = this.seeds.branchesByOrigin[originTopicId];
    if (!branch || branch.state === 'discarded') {
      throw new Error('已舍弃的静默共创不能并回');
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
      { scopes: [`branch:${originTopicId}`, `extra:${originTopicId}`, `turns:${originTopicId}`] },
    );

    // 后端 200 确认并回后同步更新本地分支会话视图状态（不改写 EntityStore / seq，也不伪造回复或背景条）
    if (!this.mockOnly) {
      branch.state = 'merged';
      branch.mergedAt = now;
      branch.mergeMode = mode;
      branch.updatedAt = now;
      this.notifyScopes([`branch:${originTopicId}`]);
    }
  }

  async discardBranch(originTopicId: string, reason?: string): Promise<void> {
    const branch = this.seeds.branchesByOrigin[originTopicId];
    // 已舍弃终态短路：绝不重复发 op，绝不覆写首次不采纳原因
    if (!branch || branch.state === 'discarded') return;

    const rawReason = reason ?? '';
    const check = validateDiscardReason(rawReason);
    if (!check.ok) {
      throw new Error(check.error ?? '不采纳原因超出字数上限');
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
      { scopes: [`branch:${originTopicId}`, `extra:${originTopicId}`] },
    );

    // 后端 200 确认舍弃后同步锁死本地分支会话视图终态（不改写 EntityStore / seq，也不伪造背景条）
    if (!this.mockOnly) {
      branch.state = 'discarded';
      branch.discardReason = cleanReason;
      branch.updatedAt = now;
      this.notifyScopes([`branch:${originTopicId}`]);
    }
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
      const matched = this.seeds.watchers.find((w) => w.id === watcherId);
      const timerEntity = this.store.getEntity('timer', watcherId);
      const topicId = opts?.topicId ?? matched?.topicId ?? timerEntity?.topic_id ?? null;
      if (!topicId) {
        throw new Error('缺少守候项归属话题标识（topic_id），无法取消');
      }
      const expectRev =
        this.resolveExpectRev('timer', watcherId) ??
        matched?.rev ??
        this.resolveExpectRev('topic', topicId);

      if (kind === 'bg') {
        const bgId = opts?.bgId ?? matched?.bgId ?? watcherId;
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

      const setAt = opts?.setAt ?? matched?.setAt ?? timerEntity?.next_at ?? null;
      if (typeof setAt !== 'number' || !Number.isFinite(setAt) || setAt <= 0) {
        throw new Error('缺少有效的预约时间戳（set_at），无法取消自动回看');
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
    const effort = health.failover.fromEffort?.trim() || health.thinking || DEFAULT_LAUNCH_EFFORT;
    const scopeInfo = this.resolveScopeTargetAndRev(scopeKey);
    await this.runOp(
      {
        kind: 'switch',
        target: scopeInfo.target,
        ...(scopeInfo.expectRev !== undefined ? { expect_rev: scopeInfo.expectRev } : {}),
        payload: { model: modelKey, effort },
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
    const scopeInfo = this.resolveScopeTargetAndRev(scopeKey);
    await this.runOp(
      {
        kind: 'switch',
        target: scopeInfo.target,
        ...(scopeInfo.expectRev !== undefined ? { expect_rev: scopeInfo.expectRev } : {}),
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

  /** 对接后端真实 recover 写命令（替换原有空壳 toast 重试按钮）。 */
  async recoverTurn(
    scopeId: string,
    jobId: string,
    action: RecoverAction = 'retry',
  ): Promise<void> {
    const numericJobId = parsePositiveJobId(jobId);
    if (!numericJobId) {
      throw new Error('缺少有效的任务编号（job_id），无法发起恢复');
    }
    const scopeInfo = this.resolveScopeTargetAndRev(scopeId);
    await this.runOp(
      {
        kind: 'recover',
        target: scopeInfo.target,
        ...(scopeInfo.expectRev !== undefined ? { expect_rev: scopeInfo.expectRev } : {}),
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
