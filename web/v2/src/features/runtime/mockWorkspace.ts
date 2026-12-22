/**
 * Covey 2.0 第一步在线工作台引擎（WorkspaceEngine）：
 * - 零演示数据（无 mockSeeds）、零 expect_rev，严格对接附录 A 冻结契约；
 * - 同代与跨代 bootstrap 均刷新 cacheEpoch，触发当前打开话题与步骤（after_seq=0）重拉；
 * - 四类写操作（say / stop / recover / answer）经白名单与互斥校验直达 POST /api/v1/ops，
 *   HTTP 202/200 返回的 result.op 即时写入 EntityStore.page_op；
 * - 明确区分 503/断网（未收下，复用原 op_id 重试）与 failed/expired（已落库失败/作废，换新 op_id 重试）。
 */
import {
  buildAnswerOpRequest,
  buildRetryTurnOpRequest,
  buildSayOpRequest,
  buildStopTurnOpRequest,
  buildWithdrawQueuedOpRequest,
  validateStep1OpRequest,
  type AnswerOpParams,
  type HubOpRequest,
  type HubOpResponse,
  type PageOpEntity,
  type TopicEntity,
} from '@v2/shared';
import { generateOpId, HubRequestError, type HubClient } from '@v2/net';
import { type EntityStore } from '@v2/store';

export type WorkspaceHubClient = Pick<HubClient, 'sendOp'> &
  Partial<
    Pick<
      HubClient,
      'getTopic' | 'getTopicByNumber' | 'getTopicTurns' | 'getTurn' | 'getTurnSteps' | 'getQuestion'
    >
  >;

export interface WorkspaceEngineOptions {
  nowSec?: () => number;
}

function asPageOpEntity(raw: unknown): PageOpEntity | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const obj = raw as Record<string, unknown>;
  const opId = typeof obj.op_id === 'string' ? obj.op_id : typeof obj.id === 'string' ? obj.id : '';
  if (!opId) return null;
  return {
    id: typeof obj.id === 'string' && obj.id ? obj.id : opId,
    op_id: opId,
    n: typeof obj.n === 'number' && Number.isFinite(obj.n) ? obj.n : 0,
    kind: typeof obj.kind === 'string' ? obj.kind : '',
    topic_id: typeof obj.topic_id === 'string' ? obj.topic_id : '',
    payload:
      obj.payload && typeof obj.payload === 'object' && !Array.isArray(obj.payload)
        ? (obj.payload as Record<string, unknown>)
        : {},
    state: (typeof obj.state === 'string' ? obj.state : 'accepted') as PageOpEntity['state'],
    message: typeof obj.message === 'string' ? obj.message : null,
    created_at: typeof obj.created_at === 'number' ? obj.created_at : Math.floor(Date.now() / 1000),
    updated_at: typeof obj.updated_at === 'number' ? obj.updated_at : Math.floor(Date.now() / 1000),
    finished_at: typeof obj.finished_at === 'number' ? obj.finished_at : null,
    rev: typeof obj.rev === 'number' && Number.isFinite(obj.rev) ? obj.rev : 1,
  };
}

export class WorkspaceEngine {
  private readonly store: EntityStore;
  private readonly hubClient?: WorkspaceHubClient;
  private readonly nowSec: () => number;
  private readonly listeners = new Set<() => void>();
  private readonly scopeListeners = new Map<string, Set<() => void>>();
  private readonly scopeVersions = new Map<string, number>();
  private readonly stoppingKeys = new Set<string>();
  private readonly selfSubmittedTokens = new Set<string>();
  private readonly topicHasMore = new Map<string, boolean>();
  private readonly topicTurnsLoaded = new Set<string>();
  private readonly stepsLoadedKeys = new Set<string>();
  private readonly inflightLoads = new Map<string, Promise<void>>();
  private unsubCursor: (() => void) | null = null;
  private lastBootstrapEpoch = 0;
  private cacheEpoch = 0;
  private version = 0;

  constructor(
    store: EntityStore,
    hubClient?: WorkspaceHubClient,
    options?: WorkspaceEngineOptions,
  ) {
    this.store = store;
    this.hubClient = hubClient;
    this.nowSec = options?.nowSec ?? (() => Math.floor(Date.now() / 1000));
    this.lastBootstrapEpoch = this.store.getCursorMeta().bootstrapEpoch;
    this.attachStoreSubscription();
  }

  /** 监听 EntityStore 游标变化：无论是跨代还是同代重取 bootstrap，均递增 cacheEpoch 触发打开话题与步骤重拉。 */
  attachStoreSubscription(): void {
    if (this.unsubCursor) return;
    this.unsubCursor = this.store.subscribeKey('cursor', () => {
      const nextEpoch = this.store.getCursorMeta().bootstrapEpoch;
      if (nextEpoch > this.lastBootstrapEpoch) {
        this.lastBootstrapEpoch = nextEpoch;
        this.invalidateRemoteCaches();
      }
    });
  }

  dispose(): void {
    this.unsubCursor?.();
    this.unsubCursor = null;
    this.inflightLoads.clear();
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
    for (const fn of this.listeners) toCall.add(fn);
    for (const fn of toCall) fn();
  }

  private invalidateRemoteCaches(): void {
    this.cacheEpoch += 1;
    this.topicHasMore.clear();
    this.topicTurnsLoaded.clear();
    this.stepsLoadedKeys.clear();
    this.inflightLoads.clear();
    const scopes = new Set<string>(this.scopeListeners.keys());
    scopes.add('cache:epoch');
    this.notifyScopes(Array.from(scopes));
  }

  isStopping(key: string): boolean {
    return this.stoppingKeys.has(key);
  }

  wasAnsweredBySelf(token: string): boolean {
    return this.selfSubmittedTokens.has(token);
  }

  markAnsweredBySelf(token: string): void {
    if (!token) return;
    this.selfSubmittedTokens.add(token);
  }

  hasMoreTurns(topicId: string): boolean {
    return Boolean(this.topicHasMore.get(topicId));
  }

  hasLoadedTopicTurns(topicId: string): boolean {
    return this.topicTurnsLoaded.has(topicId);
  }

  hasLoadedTurnSteps(jobKey: string): boolean {
    return this.stepsLoadedKeys.has(jobKey);
  }

  cacheFetchedTopic(topic: TopicEntity): void {
    if (!topic?.id) return;
    this.store.hydrateTopicBundle({ topics: [topic] });
    this.notifyScopes([`topic:${topic.id}`]);
  }

  // ── 在线只读 REST 加载（统一写入 EntityStore，不推进 WS seq） ────────────────

  async loadTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity | null> {
    const existing = this.store.getEntity('topic', topicId);
    if (existing) return existing;
    if (!this.hubClient?.getTopic) return null;
    const loaded = await this.hubClient.getTopic(topicId, signal);
    if (loaded?.id) {
      this.store.hydrateTopicBundle({ topics: [loaded] });
      this.notifyScopes([`topic:${loaded.id}`]);
      return loaded;
    }
    return null;
  }

  async loadTopicTurns(
    topicId: string,
    opts?: { beforeJobId?: string; limit?: number; signal?: AbortSignal },
  ): Promise<{ hasMore: boolean; count: number }> {
    if (!topicId || !this.hubClient?.getTopicTurns) {
      return { hasMore: false, count: 0 };
    }
    const loadKey = `turns:${topicId}:${opts?.beforeJobId ?? 'head'}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) {
      await existing;
      return { hasMore: this.hasMoreTurns(topicId), count: 0 };
    }
    const epoch = this.cacheEpoch;
    let out = { hasMore: false, count: 0 };
    const p = this.hubClient
      .getTopicTurns(topicId, {
        beforeJobId: opts?.beforeJobId,
        limit: opts?.limit ?? 50,
        signal: opts?.signal,
      })
      .then((res) => {
        if (epoch !== this.cacheEpoch) return;
        const turns = Array.isArray(res?.items) ? res.items : [];
        const checkpoints = Array.isArray(res?.checkpoints) ? res.checkpoints : [];
        const questions = Array.isArray(res?.questions) ? res.questions : [];
        this.store.hydrateTopicBundle({ turns, checkpoints, questions });
        const hasMore = Boolean(res?.has_more);
        this.topicHasMore.set(topicId, hasMore);
        this.topicTurnsLoaded.add(topicId);
        out = { hasMore, count: turns.length };
        this.notifyScopes([`turns:${topicId}`]);
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    await p;
    return out;
  }

  /** 拉取任务执行步骤：打开话题或重连后默认 after_seq=0 整批替换，确保旧步骤 running→done 不漏更。 */
  async loadTurnSteps(
    jobKey: string,
    opts?: { afterSeq?: number; limit?: number; signal?: AbortSignal },
  ): Promise<number> {
    if (!jobKey || !this.hubClient?.getTurnSteps) return 0;
    const afterSeq = opts?.afterSeq ?? 0;
    const loadKey = `steps:${jobKey}:${afterSeq}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) {
      await existing;
      return this.store.getTurnSteps(jobKey).length;
    }
    const epoch = this.cacheEpoch;
    let count = 0;
    const p = this.hubClient
      .getTurnSteps(jobKey, afterSeq, opts?.signal, opts?.limit ?? 500)
      .then((res) => {
        if (epoch !== this.cacheEpoch) return;
        const items = Array.isArray(res?.items) ? res.items : [];
        this.store.setTurnSteps(jobKey, items, afterSeq === 0 ? 'replace' : 'merge');
        this.stepsLoadedKeys.add(jobKey);
        count = items.length;
        this.notifyScopes([`steps:${jobKey}`]);
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    await p;
    return count;
  }

  async loadQuestionDetail(token: string, signal?: AbortSignal): Promise<void> {
    if (!token || !this.hubClient?.getQuestion) return;
    const loadKey = `question:${token}`;
    const existing = this.inflightLoads.get(loadKey);
    if (existing) return existing;
    const epoch = this.cacheEpoch;
    const p = this.hubClient
      .getQuestion(token, signal)
      .then((res) => {
        if (epoch !== this.cacheEpoch || !res) return;
        this.store.hydrateTopicBundle({ questions: [res] });
        this.notifyScopes([`question:${res.id}`]);
      })
      .finally(() => {
        if (this.inflightLoads.get(loadKey) === p) {
          this.inflightLoads.delete(loadKey);
        }
      });
    this.inflightLoads.set(loadKey, p);
    return p;
  }

  // ── 四类第一步写操作（统一校验白名单，无 expect_rev） ────────────────────────

  async sendStep1Op(
    req: HubOpRequest,
    opts?: { opId?: string },
  ): Promise<HubOpResponse> {
    const validationErr = validateStep1OpRequest(req);
    if (validationErr) {
      throw new Error(validationErr);
    }
    if (!this.hubClient) {
      throw new Error('尚未连接到本地直连服务，请刷新后重试');
    }

    const opId = opts?.opId?.trim() || generateOpId();
    const existing = this.store.getOp(opId);
    if (existing) {
      this.store.markOpRetrying(opId);
    } else {
      this.store.enqueueOp(req, { opId });
    }

    try {
      const response = await this.hubClient.sendOp(req, opId);
      if (!response || response.ok !== true) {
        const apiError = {
          code: 'internal_error' as const,
          message: '服务端未确认收下该操作，请稍后重试',
        };
        this.store.failOp(opId, apiError);
        throw new HubRequestError(500, apiError);
      }

      const returnedOp = asPageOpEntity(response.result?.op);
      if (returnedOp) {
        this.store.upsertPageOp(returnedOp);
      }
      this.store.acknowledgeOp(opId, response);
      return response;
    } catch (err) {
      if (err instanceof HubRequestError) {
        this.store.failOp(opId, err.apiError);
        throw err;
      }
      const message = err instanceof Error ? err.message : '网络异常，请按原编号重试';
      const apiError = { code: 'hub_unavailable' as const, message };
      this.store.failOp(opId, apiError);
      throw err;
    }
  }

  /**
   * 503 / 断网等未收到 HTTP 202 的传输失败：复用原 op_id 发起幂等重试。
   */
  async retryFailedOp(opId: string): Promise<HubOpResponse | null> {
    const record = this.store.getOp(opId);
    if (!record || record.status !== 'failed') return null;
    const req: HubOpRequest = {
      kind: record.kind,
      target: record.target,
      payload: record.payload,
    };
    return this.sendStep1Op(req, { opId: record.opId });
  }

  /**
   * 服务端收件已落成 failed / expired：必须生成新 op_id 重新发起。
   */
  async retryServerPageOp(pageOp: PageOpEntity): Promise<HubOpResponse> {
    if (pageOp.state !== 'failed' && pageOp.state !== 'expired') {
      throw new Error('只有未办成或已超时作废的操作才能换新编号重发');
    }
    const req: HubOpRequest = {
      kind: pageOp.kind as HubOpRequest['kind'],
      target: { topic_id: pageOp.topic_id },
      payload: { ...(pageOp.payload ?? {}) },
    };
    return this.sendStep1Op(req, { opId: generateOpId() });
  }

  dismissFailedOp(opId: string): void {
    this.store.dismissOp(opId);
  }

  async sendMessage(
    topicId: string,
    text: string,
    opts?: { delivery?: 'steer' | 'queue'; seenStatus?: string },
  ): Promise<HubOpResponse> {
    const req = buildSayOpRequest({
      topicId,
      text,
      delivery: opts?.delivery,
      seenStatus: opts?.seenStatus,
    });
    return this.sendStep1Op(req);
  }

  async stopRunByJobId(
    topicId: string,
    targetJobId: string | number,
    opts?: { jobKey?: string; seenStatus?: string },
  ): Promise<HubOpResponse> {
    const req = buildStopTurnOpRequest({
      topicId,
      targetJobId,
      seenStatus: opts?.seenStatus,
    });
    const lockKey = String(req.payload.target_job_id || opts?.jobKey || topicId);
    if (this.stoppingKeys.has(lockKey)) {
      throw new Error('正在发送停止请求，请稍候');
    }
    this.stoppingKeys.add(lockKey);
    this.notifyScopes(['stopping']);
    try {
      return await this.sendStep1Op(req);
    } finally {
      this.stoppingKeys.delete(lockKey);
      this.notifyScopes(['stopping']);
    }
  }

  async withdrawQueuedTurn(
    topicId: string,
    jobId: string | number,
    opts?: { seenStatus?: string },
  ): Promise<HubOpResponse> {
    const req = buildWithdrawQueuedOpRequest({
      topicId,
      jobId,
      seenStatus: opts?.seenStatus,
    });
    return this.sendStep1Op(req);
  }

  async retryTurn(
    topicId: string,
    jobId: string | number,
    opts?: { seenStatus?: string },
  ): Promise<HubOpResponse> {
    const req = buildRetryTurnOpRequest({
      topicId,
      jobId,
      seenStatus: opts?.seenStatus,
    });
    return this.sendStep1Op(req);
  }

  async submitQuestionAnswer(params: AnswerOpParams): Promise<HubOpResponse> {
    const req = buildAnswerOpRequest(params);
    if (
      params.mode === 'normal' ||
      params.mode === 'skip' ||
      params.mode === 'delegate' ||
      params.mode === 'aside'
    ) {
      this.markAnsweredBySelf(params.token);
    }
    return this.sendStep1Op(req);
  }

  now(): number {
    return this.nowSec();
  }
}

export { WorkspaceEngine as MockWorkspaceEngine };
