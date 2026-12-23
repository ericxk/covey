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
  type HubErrorCode,
  type HubOpRequest,
  type HubOpResponse,
  type PageOpEntity,
  type TopicEntity,
  type TurnStepEntity,
} from '@v2/shared';
import {
  advanceNormalReconnectTracker,
  createNormalReconnectTracker,
  formatHubErrorMessage,
  generateOpId,
  HubRequestError,
  NETWORK_ERROR_ZH,
  type HubClient,
  type NormalReconnectTracker,
} from '@v2/net';
import { type EntityStore, type InflightOpRecord } from '@v2/store';

const NON_RETRYABLE_ERROR_CODES: ReadonlySet<string> = new Set([
  'bad_request',
  'unauthorized',
  'forbidden',
  'csrf_invalid',
  'origin_invalid',
  'not_found',
  'op_id_missing',
  'op_id_conflict',
  'rev_conflict',
  'generation_changed',
  'cursor_expired',
  'unsupported_op',
]);

/** 判断错误码是否适合复用原 op_id 重试（排除 4xx 客户端拒绝）。 */
export function isRetryableApiErrorCode(code: string | undefined): boolean {
  if (!code) return true;
  return !NON_RETRYABLE_ERROR_CODES.has(code);
}

/** 仅对网络异常、超时、5xx 或 429 保留原 op_id 幂等重试；400/409 等 4xx 拒绝不得进入原号重试。 */
export function isRetryableTransportError(err: unknown): boolean {
  if (!(err instanceof HubRequestError)) return true;
  if (err.status === 0 || err.status >= 500 || err.status === 429) return true;
  if (err.status >= 400 && err.status < 500) return false;
  return isRetryableApiErrorCode(err.code);
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj)
    .filter((k) => obj[k] !== undefined)
    .sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(obj[k])}`).join(',')}}`;
}

/** 判断某条待重试答题失败操作是否与新请求内容完全一致，仅内容未变且传输未确认时才允许沿用原 op_id。 */
export function canReuseFailedAnswerOp(
  op: InflightOpRecord | null | undefined,
  req: HubOpRequest,
): boolean {
  if (!op || op.kind !== 'answer' || op.status !== 'failed') return false;
  if (!isRetryableApiErrorCode(op.error?.code)) return false;
  if ((op.target?.topic_id ?? '') !== (req.target?.topic_id ?? '')) return false;
  return canonicalJson(op.payload) === canonicalJson(req.payload);
}

/** 判断终态任务展开执行过程时是否需要从服务端 after_seq=0 拉取步骤（未加载、重连失效或当前为空）。 */
export function shouldFetchStepsOnExpand(params: {
  stepsLoaded: boolean;
  cachedStepCount: number;
}): boolean {
  return !params.stepsLoaded || params.cachedStepCount === 0;
}

function answerActionMode(payload: Record<string, unknown> | undefined): string {
  if (!payload) return 'normal';
  for (const key of ['skip', 'delegate', 'aside', 'restore', 'hold_auto', 'stop_auto', 'override_auto']) {
    if (payload[key] === true) return key;
  }
  return 'normal';
}

function answerSelfMarkTransition(req: HubOpRequest): { token: string; mark: boolean } | null {
  if (req.kind !== 'answer') return null;
  const token = typeof req.payload.token === 'string' ? req.payload.token.trim() : '';
  if (!token) return null;
  if (req.payload.restore === true || req.payload.override_auto === true) {
    return { token, mark: false };
  }
  if (
    req.payload.aside === true ||
    req.payload.hold_auto === true ||
    req.payload.stop_auto === true
  ) {
    return null;
  }
  return { token, mark: true };
}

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
  private unsubConn: (() => void) | null = null;
  private lastBootstrapEpoch = 0;
  private readonly reconnectTracker: NormalReconnectTracker;
  private cacheEpoch = 0;
  private stepsEpoch = 0;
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
    this.reconnectTracker = createNormalReconnectTracker(this.store.getConnMeta().connState);
    this.attachStoreSubscription();
  }

  /** 监听 EntityStore 游标与连接态：bootstrap 重取刷全量缓存，WS 普通重连使步骤缓存失效待按需重拉。 */
  attachStoreSubscription(): void {
    if (!this.unsubCursor) {
      this.unsubCursor = this.store.subscribeKey('cursor', () => {
        const nextEpoch = this.store.getCursorMeta().bootstrapEpoch;
        if (nextEpoch > this.lastBootstrapEpoch) {
          this.lastBootstrapEpoch = nextEpoch;
          this.reconnectTracker.pending = false;
          this.invalidateRemoteCaches();
        }
      });
    }
    if (!this.unsubConn) {
      this.unsubConn = this.store.subscribeKey('conn', () => {
        if (advanceNormalReconnectTracker(this.reconnectTracker, this.store.getConnMeta().connState)) {
          this.invalidateStepsCache();
        }
      });
    }
  }

  dispose(): void {
    this.unsubCursor?.();
    this.unsubCursor = null;
    this.unsubConn?.();
    this.unsubConn = null;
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
    this.stepsEpoch += 1;
    this.topicHasMore.clear();
    this.topicTurnsLoaded.clear();
    this.stepsLoadedKeys.clear();
    this.inflightLoads.clear();
    const scopes = new Set<string>(this.scopeListeners.keys());
    scopes.add('cache:epoch');
    scopes.add('steps:epoch');
    this.notifyScopes(Array.from(scopes));
  }

  getStepsEpoch(): number {
    return this.stepsEpoch;
  }

  /** WS 普通重连后使已缓存步骤失效：不立即批量发请求，由已展开/运行中任务按需从 after_seq=0 重拉。 */
  invalidateStepsCache(): void {
    this.stepsEpoch += 1;
    const invalidatedKeys = Array.from(this.stepsLoadedKeys);
    this.stepsLoadedKeys.clear();
    for (const key of Array.from(this.inflightLoads.keys())) {
      if (key.startsWith('steps:')) {
        this.inflightLoads.delete(key);
      }
    }
    const scopes = new Set<string>(['steps:epoch']);
    for (const jobKey of invalidatedKeys) {
      scopes.add(`steps:${jobKey}`);
    }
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
    this.notifyScopes([`answer:${token}`]);
  }

  clearAnsweredBySelf(token: string): void {
    if (!token) return;
    if (this.selfSubmittedTokens.delete(token)) {
      this.notifyScopes([`answer:${token}`]);
    }
  }

  /** 查找同题卡、未确认送达（503/断网）且允许按原 op_id 幂等重试的失败操作（传入预期载荷时须完全一致）。 */
  getRetryableFailedAnswerOp(
    token: string,
    actionMode?: string,
    expectedReq?: HubOpRequest,
  ): InflightOpRecord | null {
    const clean = token.trim();
    if (!clean) return null;
    const ops = this.store.getInflightOps();
    for (let i = ops.length - 1; i >= 0; i -= 1) {
      const op = ops[i];
      if (
        op.kind === 'answer' &&
        op.status === 'failed' &&
        op.payload?.token === clean &&
        isRetryableApiErrorCode(op.error?.code) &&
        (!actionMode || answerActionMode(op.payload) === actionMode) &&
        (!expectedReq || canReuseFailedAnswerOp(op, expectedReq))
      ) {
        return op;
      }
    }
    return null;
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
    const sEpoch = this.stepsEpoch;
    const getTurnSteps = this.hubClient.getTurnSteps.bind(this.hubClient);
    const limit = opts?.limit ?? 500;
    const before = new Map(this.store.getTurnSteps(jobKey).map((s) => [s.step_seq, s]));
    let count = 0;
    const p = (async (): Promise<void> => {
      const bySeq = new Map<number, TurnStepEntity>();
      let cursor = afterSeq;
      for (let page = 0; page < 100; page += 1) {
        const res = await getTurnSteps(jobKey, cursor, opts?.signal, limit);
        if (epoch !== this.cacheEpoch || sEpoch !== this.stepsEpoch) return;
        const items = Array.isArray(res?.items) ? res.items : [];
        let maxSeq = cursor;
        for (const item of items) {
          bySeq.set(item.step_seq, item);
          if (item.step_seq > maxSeq) maxSeq = item.step_seq;
        }
        if (!res?.has_more || maxSeq <= cursor) break;
        cursor = maxSeq;
      }
      // 请求在途期间由 WS 推来更新或新增的步骤比 REST 快照更新，必须保留推送结果。
      for (const cur of this.store.getTurnSteps(jobKey)) {
        if (before.get(cur.step_seq) !== cur) {
          bySeq.set(cur.step_seq, cur);
        }
      }
      const merged = Array.from(bySeq.values());
      this.store.setTurnSteps(jobKey, merged, afterSeq === 0 ? 'replace' : 'merge');
      this.stepsLoadedKeys.add(jobKey);
      count = merged.length;
      this.notifyScopes([`steps:${jobKey}`]);
    })()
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
      // 同一题卡提交成功后，无论本次是否沿用原号，一并清掉该题残留的其他失败记录。
      if (req.kind === 'answer' && typeof req.payload.token === 'string' && req.payload.token.trim()) {
        const cleanToken = req.payload.token.trim();
        for (const op of this.store.getInflightOps()) {
          if (op.kind === 'answer' && op.status === 'failed' && op.payload?.token === cleanToken) {
            this.store.dismissOp(op.opId);
          }
        }
      }
      // 同话题同正文发话提交成功后，顺手清掉残留的同内容失败记录，避免成功后再留旧红条。
      if (req.kind === 'say' && typeof req.payload.text === 'string' && req.payload.text.trim()) {
        const cleanTopicId = req.target?.topic_id ?? '';
        const cleanText = req.payload.text.trim();
        for (const op of this.store.getInflightOps()) {
          if (
            op.kind === 'say' &&
            op.status === 'failed' &&
            (op.target?.topic_id ?? '') === cleanTopicId &&
            typeof op.payload?.text === 'string' &&
            op.payload.text.trim() === cleanText
          ) {
            this.store.dismissOp(op.opId);
          }
        }
      }
      // 仅在服务端明确确认收下（202/200 ok:true）后按动作类型更新本端已答标记：
      // normal/skip/delegate 置位，restore/override_auto 重开时清位，aside/hold_auto/stop_auto 与失败请求绝不置位。
      const selfTransition = answerSelfMarkTransition(req);
      if (selfTransition) {
        if (selfTransition.mark) {
          this.markAnsweredBySelf(selfTransition.token);
        } else {
          this.clearAnsweredBySelf(selfTransition.token);
        }
      }
      return response;
    } catch (err) {
      if (err instanceof HubRequestError) {
        if (isRetryableTransportError(err)) {
          this.store.failOp(opId, err.apiError);
        } else {
          this.store.dismissOp(opId);
        }
        throw err;
      }
      const message = formatHubErrorMessage(err, NETWORK_ERROR_ZH);
      const apiError: { code: HubErrorCode; message: string } = {
        code: 'hub_unavailable',
        message,
      };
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
    if (!isRetryableApiErrorCode(record.error?.code)) {
      this.store.dismissOp(opId);
      return null;
    }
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
    // 仅 503/断网无回音且内容完全未变时沿用原 op_id；明确 400 失败或用户修改过内容必须用新 op_id 防 409 冲突。
    const pendingFailed = this.getRetryableFailedAnswerOp(
      params.token,
      answerActionMode(req.payload),
      req,
    );
    return this.sendStep1Op(req, pendingFailed ? { opId: pendingFailed.opId } : undefined);
  }

  now(): number {
    return this.nowSec();
  }
}

export { WorkspaceEngine as MockWorkspaceEngine };
