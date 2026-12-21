/**
 * 轻量化乐观叠加器：
 * 仅管理在途 client_op_id 的不可变 overlay，不破坏服务端真源实体；
 * 回执 ack 记录代际与 seq 等待增量流抵达自动收口，失败保留 patch 并撤除 overlay 支持幂等重试。
 */
import type {
  HubApiError,
  HubOpRequest,
  HubOpResponse,
  HubWriteOpKind,
  WsEntityType,
} from '@v2/shared';
import { generateOpId, HubRequestError, isWriteOpKind, type HubClient } from '@v2/net';

export type InflightStatus = 'pending' | 'retrying' | 'acked' | 'failed';

export interface OptimisticPatch {
  entity: WsEntityType;
  id: string;
  fields: Record<string, unknown>;
}

export interface InflightOpRecord {
  opId: string;
  kind: HubWriteOpKind;
  target: HubOpRequest['target'];
  expectRev?: number;
  payload: Record<string, unknown>;
  patch?: OptimisticPatch;
  status: InflightStatus;
  sentAt: number;
  attempts: number;
  settledSeq?: number;
  settledGeneration?: string;
  ackedAt?: number;
  error?: HubApiError;
}

export interface ReconcileResult {
  settled: number;
  affectedKeys: string[];
}

export interface ReconcileOptions {
  settleOtherGenerations?: boolean;
  maxAckAgeMs?: number;
  now?: number;
}

function sameOpTarget(a: HubOpRequest['target'], b: HubOpRequest['target']): boolean {
  return (
    (a.topic_id ?? null) === (b.topic_id ?? null) &&
    (a.project_id ?? null) === (b.project_id ?? null) &&
    (a.job_id ?? null) === (b.job_id ?? null)
  );
}

/** 根据常见本地写命令自动推导可逆的乐观 overlay；其余复杂命令仅追踪在途状态不猜字段。 */
export function deriveOptimisticPatch(req: HubOpRequest): OptimisticPatch | undefined {
  const topicId = req.target.topic_id ?? undefined;
  const projectId = req.target.project_id ?? undefined;
  const p = req.payload;

  switch (req.kind) {
    case 'seen':
      return topicId ? { entity: 'topic', id: topicId, fields: { unread: false } } : undefined;
    case 'mark_unseen':
      return topicId ? { entity: 'topic', id: topicId, fields: { unread: true } } : undefined;
    case 'dismiss':
      return topicId
        ? { entity: 'topic', id: topicId, fields: { dismissed: true, unread: false } }
        : undefined;
    case 'topic_pin':
      if (!topicId) return undefined;
      return {
        entity: 'topic',
        id: topicId,
        fields: {
          pinned_at:
            p.pinned === false
              ? null
              : typeof p.at === 'number' && Number.isFinite(p.at) && p.at > 0
                ? p.at
                : Math.floor(Date.now() / 1000),
        },
      };
    case 'topic_rename':
      if (!topicId || typeof p.title !== 'string') return undefined;
      return { entity: 'topic', id: topicId, fields: { title: p.title } };
    case 'topic_move': {
      if (!topicId) return undefined;
      const hasProjectKey = 'project_key' in p && p.project_key !== undefined;
      const hasProjectId = 'project_id' in p && p.project_id !== undefined;
      if (!hasProjectKey && !hasProjectId) return undefined;
      const rawKey = hasProjectKey ? p.project_key : p.project_id;
      const nextProjectId =
        typeof rawKey === 'string' && rawKey.trim() ? rawKey.trim() : null;
      return { entity: 'topic', id: topicId, fields: { project_id: nextProjectId } };
    }
    case 'topic_custody': {
      if (!topicId) return undefined;
      const nextCustody =
        p.custody === 'owner' || p.custody === 'owner_driven'
          ? 'owner'
          : p.custody === 'lead' || p.custody === 'delegated'
            ? 'lead'
            : null;
      if (!nextCustody) return undefined;
      return { entity: 'topic', id: topicId, fields: { custody: nextCustody } };
    }
    case 'topic_desk': {
      if (!topicId) return undefined;
      if (p.state === 'open') {
        return { entity: 'topic_desk', id: topicId, fields: { in_desk: true, closed: false } };
      }
      if (p.state === 'closed') {
        return { entity: 'topic_desk', id: topicId, fields: { in_desk: false, closed: true } };
      }
      const fields: Record<string, unknown> = {};
      if (typeof p.in_desk === 'boolean') fields.in_desk = p.in_desk;
      if (typeof p.closed === 'boolean') fields.closed = p.closed;
      if (Object.keys(fields).length === 0) return undefined;
      return { entity: 'topic_desk', id: topicId, fields };
    }
    case 'project_update':
      if (!projectId || typeof p.title !== 'string') return undefined;
      return { entity: 'project', id: projectId, fields: { title: p.title } };
    default:
      return undefined;
  }
}

export class OptimisticOpsManager {
  private readonly ops = new Map<string, InflightOpRecord>();
  private readonly opOrder = new Map<string, number>();
  private readonly entityOps = new Map<string, string[]>();
  private readonly entityOverlayVer = new Map<string, number>();
  private snapshotCache: readonly InflightOpRecord[] = Object.freeze([]);
  private version = 0;
  private nextOrder = 1;

  private entityKey(entity: WsEntityType, id: string): string {
    return `${entity}:${id}`;
  }

  private bumpEntity(entity: WsEntityType, id: string): string {
    const key = this.entityKey(entity, id);
    this.entityOverlayVer.set(key, (this.entityOverlayVer.get(key) ?? 0) + 1);
    return key;
  }

  private rebuildSnapshot(): void {
    this.version += 1;
    this.snapshotCache = Object.freeze(Array.from(this.ops.values()));
  }

  private linkEntityOp(entity: WsEntityType, id: string, opId: string): void {
    const key = this.entityKey(entity, id);
    const list = this.entityOps.get(key) ?? [];
    if (list.includes(opId)) return;
    const order = this.opOrder.get(opId) ?? this.nextOrder;
    let insertAt = list.length;
    for (let i = 0; i < list.length; i += 1) {
      const existingOrder = this.opOrder.get(list[i]) ?? 0;
      if (order < existingOrder) {
        insertAt = i;
        break;
      }
    }
    list.splice(insertAt, 0, opId);
    this.entityOps.set(key, list);
  }

  getVersion(): number {
    return this.version;
  }

  getEntityOverlayVersion(entity: WsEntityType, id: string): number {
    return this.entityOverlayVer.get(this.entityKey(entity, id)) ?? 0;
  }

  hasActiveEntityOverlay(entity: WsEntityType): boolean {
    const prefix = `${entity}:`;
    for (const [key, list] of this.entityOps.entries()) {
      if (key.startsWith(prefix) && list.length > 0) return true;
    }
    return false;
  }

  hasActiveOverlayFor(entity: WsEntityType, id: string): boolean {
    const list = this.entityOps.get(this.entityKey(entity, id));
    if (!list || list.length === 0) return false;
    for (const opId of list) {
      const rec = this.ops.get(opId);
      if (rec?.patch && rec.status !== 'failed') return true;
    }
    return false;
  }

  hasAckedOps(): boolean {
    for (const rec of this.ops.values()) {
      if (rec.status === 'acked') return true;
    }
    return false;
  }

  /** 返回当前代际下最早到期 acked 操作的剩余毫秒数；无符合条件记录时返回 null。 */
  getNextAckExpiryMs(
    maxAckAgeMs: number,
    currentGeneration?: string,
    now: number = Date.now(),
  ): number | null {
    let earliestAckedAt = Infinity;
    for (const rec of this.ops.values()) {
      if (rec.status !== 'acked' || rec.ackedAt === undefined) continue;
      const isDifferentGen =
        Boolean(currentGeneration && rec.settledGeneration) &&
        rec.settledGeneration !== currentGeneration;
      if (isDifferentGen) continue;
      if (rec.ackedAt < earliestAckedAt) earliestAckedAt = rec.ackedAt;
    }
    if (!Number.isFinite(earliestAckedAt)) return null;
    return Math.max(0, earliestAckedAt + maxAckAgeMs - now);
  }

  getAll(): readonly InflightOpRecord[] {
    return this.snapshotCache;
  }

  get(opId: string): InflightOpRecord | undefined {
    return this.ops.get(opId);
  }

  enqueue(
    req: HubOpRequest,
    options?: { opId?: string; patch?: OptimisticPatch; now?: number },
  ): { record: InflightOpRecord; affectedKey: string | null } {
    if (!isWriteOpKind(req.kind)) {
      throw new Error(`非法写命令：${String(req.kind)}`);
    }
    const opId = options?.opId?.trim() || generateOpId();
    const existing = this.ops.get(opId);
    if (existing) {
      if (existing.kind !== req.kind || !sameOpTarget(existing.target, req.target)) {
        throw new Error(`操作号 ${opId} 已被其他写操作占用，不能跨目标复用`);
      }
      if (existing.status === 'acked') {
        return { record: existing, affectedKey: null };
      }
      const retried = this.markRetrying(opId, options?.now);
      return { record: retried.record ?? existing, affectedKey: retried.affectedKey };
    }

    const patch = options?.patch ?? deriveOptimisticPatch(req);
    const record: InflightOpRecord = {
      opId,
      kind: req.kind,
      target: { ...req.target },
      expectRev: req.expect_rev,
      payload: { ...req.payload },
      patch,
      status: 'pending',
      sentAt: options?.now ?? Date.now(),
      attempts: 1,
    };
    this.ops.set(opId, record);
    this.opOrder.set(opId, this.nextOrder++);

    let affectedKey: string | null = null;
    if (patch) {
      this.linkEntityOp(patch.entity, patch.id, opId);
      affectedKey = this.bumpEntity(patch.entity, patch.id);
    }
    this.rebuildSnapshot();
    return { record, affectedKey };
  }

  /** 标记用同一 opId 发起幂等重试（从 failed 恢复时按原顺序重挂乐观 overlay）。 */
  markRetrying(
    opId: string,
    now?: number,
  ): { record: InflightOpRecord | null; affectedKey: string | null } {
    const prev = this.ops.get(opId);
    if (!prev || prev.status === 'acked') return { record: null, affectedKey: null };
    const next: InflightOpRecord = {
      ...prev,
      status: 'retrying',
      attempts: prev.attempts + 1,
      sentAt: now ?? Date.now(),
      error: undefined,
    };
    this.ops.set(opId, next);
    let affectedKey: string | null = null;
    if (next.patch) {
      this.linkEntityOp(next.patch.entity, next.patch.id, opId);
      affectedKey = this.bumpEntity(next.patch.entity, next.patch.id);
    }
    this.rebuildSnapshot();
    return { record: next, affectedKey };
  }

  /** 收到 POST /api/v1/ops 成功回执：仅同代且 store.seq 已追上时当场收口，否则保留 overlay 等 delta/bootstrap。 */
  acknowledge(
    opId: string,
    response: HubOpResponse,
    currentSeq: number,
    currentGeneration?: string,
    now?: number,
  ): { settled: boolean; affectedKey: string | null } {
    const prev = this.ops.get(opId);
    if (!prev) return { settled: false, affectedKey: null };
    const sameGeneration =
      !currentGeneration || !response.generation || currentGeneration === response.generation;
    if (sameGeneration && currentSeq >= response.seq) {
      const affectedKey = this.removeInternal(opId);
      this.rebuildSnapshot();
      return { settled: true, affectedKey };
    }
    this.ops.set(opId, {
      ...prev,
      status: 'acked',
      settledSeq: response.seq,
      settledGeneration: response.generation,
      ackedAt: now ?? Date.now(),
      error: undefined,
    });
    this.rebuildSnapshot();
    return { settled: false, affectedKey: null };
  }

  /** 写命令失败：撤除乐观 overlay 还原真源实体，并保留 patch 供后续按原 opId 幂等重试；已 acked 操作不得回退。 */
  fail(opId: string, error: HubApiError): { affectedKey: string | null } {
    const prev = this.ops.get(opId);
    if (!prev || prev.status === 'acked') return { affectedKey: null };
    let affectedKey: string | null = null;
    if (prev.patch) {
      this.unlinkEntityOp(prev.patch.entity, prev.patch.id, opId);
      affectedKey = this.bumpEntity(prev.patch.entity, prev.patch.id);
    }
    this.ops.set(opId, {
      ...prev,
      status: 'failed',
      error,
    });
    this.rebuildSnapshot();
    return { affectedKey };
  }

  dismiss(opId: string): { dismissed: boolean; affectedKey: string | null } {
    if (!this.ops.has(opId)) return { dismissed: false, affectedKey: null };
    const affectedKey = this.removeInternal(opId);
    this.rebuildSnapshot();
    return { dismissed: true, affectedKey };
  }

  dismissFailed(): { dismissed: number; affectedKeys: string[] } {
    let dismissed = 0;
    const affectedKeys: string[] = [];
    for (const [opId, rec] of Array.from(this.ops.entries())) {
      if (rec.status !== 'failed') continue;
      const key = this.removeInternal(opId);
      dismissed += 1;
      if (key) affectedKeys.push(key);
    }
    if (dismissed > 0) this.rebuildSnapshot();
    return { dismissed, affectedKeys };
  }

  /** 当 WS delta 或 bootstrap 推进游标/切代时，收口同代已追平、跨代旧 acked 或超时兜底操作。 */
  reconcileSeq(seq: number, generation?: string, opts?: ReconcileOptions): ReconcileResult {
    const affectedKeys: string[] = [];
    let settled = 0;
    const now = opts?.now ?? Date.now();
    const maxAckAgeMs = opts?.maxAckAgeMs;
    const settleOtherGenerations = Boolean(opts?.settleOtherGenerations);

    for (const [opId, rec] of Array.from(this.ops.entries())) {
      if (rec.status !== 'acked') continue;
      const hasBothGen = Boolean(generation && rec.settledGeneration);
      const isDifferentGen = hasBothGen && rec.settledGeneration !== generation;
      const isSameGenCaughtUp =
        !isDifferentGen && rec.settledSeq !== undefined && rec.settledSeq <= seq;
      const isStaleOtherGen = settleOtherGenerations && isDifferentGen;
      const isExpiredFallback =
        !isDifferentGen &&
        maxAckAgeMs !== undefined &&
        rec.ackedAt !== undefined &&
        now - rec.ackedAt >= maxAckAgeMs;

      if (isSameGenCaughtUp || isStaleOtherGen || isExpiredFallback) {
        const key = this.removeInternal(opId);
        settled += 1;
        if (key) affectedKeys.push(key);
      }
    }

    if (settled > 0) {
      this.rebuildSnapshot();
    }
    return { settled, affectedKeys };
  }

  clear(): string[] {
    const keys = new Set<string>(this.entityOps.keys());
    for (const rec of this.ops.values()) {
      if (rec.patch) keys.add(this.entityKey(rec.patch.entity, rec.patch.id));
    }
    for (const key of keys) {
      this.entityOverlayVer.set(key, (this.entityOverlayVer.get(key) ?? 0) + 1);
    }
    const hadAny = this.ops.size > 0;
    this.ops.clear();
    this.opOrder.clear();
    this.entityOps.clear();
    if (hadAny) this.rebuildSnapshot();
    return Array.from(keys);
  }

  /** 按入队顺序叠加作用于指定实体的在途 overlay；无在途 overlay 时零拷贝返回原对象。 */
  applyOverlay<T extends object>(entity: WsEntityType, id: string, base: T): T {
    const list = this.entityOps.get(this.entityKey(entity, id));
    if (!list || list.length === 0) return base;
    let merged: Record<string, unknown> | null = null;
    for (const opId of list) {
      const rec = this.ops.get(opId);
      if (!rec?.patch || rec.status === 'failed') continue;
      merged = Object.assign({}, merged ?? (base as Record<string, unknown>), rec.patch.fields);
    }
    return (merged ?? base) as T;
  }

  private unlinkEntityOp(entity: WsEntityType, id: string, opId: string): void {
    const key = this.entityKey(entity, id);
    const list = this.entityOps.get(key);
    if (!list) return;
    const filtered = list.filter((item) => item !== opId);
    if (filtered.length === 0) {
      this.entityOps.delete(key);
    } else {
      this.entityOps.set(key, filtered);
    }
  }

  private removeInternal(opId: string): string | null {
    const prev = this.ops.get(opId);
    if (!prev) return null;
    this.ops.delete(opId);
    this.opOrder.delete(opId);
    if (prev.patch) {
      this.unlinkEntityOp(prev.patch.entity, prev.patch.id, opId);
      return this.bumpEntity(prev.patch.entity, prev.patch.id);
    }
    return null;
  }
}

export interface OptimisticStoreTarget {
  getSeq(): number;
  getOp?(opId: string): InflightOpRecord | undefined;
  enqueueOp(
    req: HubOpRequest,
    options?: { opId?: string; patch?: OptimisticPatch },
  ): InflightOpRecord;
  markOpRetrying?(opId: string): InflightOpRecord | null;
  acknowledgeOp(opId: string, res: HubOpResponse): void;
  failOp(opId: string, error: HubApiError): void;
}

function buildRejectedOpError(res: HubOpResponse): HubRequestError {
  const resultObj = res?.result && typeof res.result === 'object' ? res.result : null;
  const rawMessage =
    resultObj && typeof resultObj.message === 'string' && resultObj.message.trim()
      ? resultObj.message.trim()
      : '服务端拒绝了该写操作';
  return new HubRequestError(200, {
    code: 'bad_request',
    message: rawMessage,
  });
}

/** 端到端发送幂等写命令：入队乐观叠加 → POST /api/v1/ops → 校 res.ok 按回执或错误收口/回滚。 */
export async function executeOptimisticOp(
  store: OptimisticStoreTarget,
  client: Pick<HubClient, 'sendOp'>,
  req: HubOpRequest,
  options?: { opId?: string; patch?: OptimisticPatch; signal?: AbortSignal },
): Promise<HubOpResponse> {
  const record = store.enqueueOp(req, options);
  try {
    const res = await client.sendOp(req, record.opId, options?.signal);
    if (!res || res.ok === false) {
      throw buildRejectedOpError(res);
    }
    store.acknowledgeOp(record.opId, res);
    return res;
  } catch (err) {
    if (store.getOp?.(record.opId)?.status !== 'acked') {
      const apiError: HubApiError =
        err instanceof HubRequestError
          ? err.apiError
          : {
              code: 'hub_unavailable',
              message: err instanceof Error ? err.message : String(err),
            };
      store.failOp(record.opId, apiError);
    }
    throw err;
  }
}

/** 基于已有 failed/pending opId 发起幂等重试，重挂保留的乐观 overlay 并复用原 opId。 */
export async function retryOptimisticOp(
  store: OptimisticStoreTarget,
  client: Pick<HubClient, 'sendOp'>,
  opId: string,
  signal?: AbortSignal,
): Promise<HubOpResponse> {
  const retried = store.markOpRetrying?.(opId);
  if (!retried) {
    throw new Error(`找不到可重试的在途操作：${opId}`);
  }
  const req: HubOpRequest = {
    kind: retried.kind,
    target: retried.target,
    ...(retried.expectRev !== undefined ? { expect_rev: retried.expectRev } : {}),
    payload: retried.payload,
  };
  try {
    const res = await client.sendOp(req, retried.opId, signal);
    if (!res || res.ok === false) {
      throw buildRejectedOpError(res);
    }
    store.acknowledgeOp(retried.opId, res);
    return res;
  } catch (err) {
    const apiError: HubApiError =
      err instanceof HubRequestError
        ? err.apiError
        : {
            code: 'hub_unavailable',
            message: err instanceof Error ? err.message : String(err),
          };
    store.failOp(retried.opId, apiError);
    throw err;
  }
}
