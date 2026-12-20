/**
 * 轻量化乐观叠加器（~230 行，取代旧 2,720 行 pendingOps.ts）：
 * 仅管理在途 client_op_id 的不可变 overlay，不破坏服务端真源实体；
 * 回执 ack 后等待对应 seq 的 delta 抵达自动收口，失败立刻撤回 overlay，支持按原 opId 幂等重试。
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
  error?: HubApiError;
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
        fields: { pinned_at: p.pinned === false ? null : Date.now() },
      };
    case 'topic_rename':
      if (!topicId || typeof p.title !== 'string') return undefined;
      return { entity: 'topic', id: topicId, fields: { title: p.title } };
    case 'topic_custody':
      if (!topicId || (p.custody !== 'owner' && p.custody !== 'lead')) return undefined;
      return { entity: 'topic', id: topicId, fields: { custody: p.custody } };
    case 'topic_desk':
      if (!topicId) return undefined;
      return {
        entity: 'topic_desk',
        id: topicId,
        fields: {
          ...(typeof p.in_desk === 'boolean' ? { in_desk: p.in_desk } : {}),
          ...(typeof p.closed === 'boolean' ? { closed: p.closed } : {}),
        },
      };
    case 'project_update':
      if (!projectId || typeof p.title !== 'string') return undefined;
      return { entity: 'project', id: projectId, fields: { title: p.title } };
    default:
      return undefined;
  }
}

export class OptimisticOpsManager {
  private readonly ops = new Map<string, InflightOpRecord>();
  private readonly entityOps = new Map<string, string[]>();
  private readonly entityOverlayVer = new Map<string, number>();
  private snapshotCache: readonly InflightOpRecord[] = Object.freeze([]);
  private version = 0;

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

  getVersion(): number {
    return this.version;
  }

  getEntityOverlayVersion(entity: WsEntityType, id: string): number {
    return this.entityOverlayVer.get(this.entityKey(entity, id)) ?? 0;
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

    let affectedKey: string | null = null;
    if (patch) {
      const key = this.bumpEntity(patch.entity, patch.id);
      const list = this.entityOps.get(key) ?? [];
      list.push(opId);
      this.entityOps.set(key, list);
      affectedKey = key;
    }
    this.rebuildSnapshot();
    return { record, affectedKey };
  }

  /** 标记用同一 opId 发起幂等重试（服务端 client_ops 保证不重复执行）。 */
  markRetrying(opId: string, now?: number): { record: InflightOpRecord | null; affectedKey: string | null } {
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
    const affectedKey = next.patch ? this.bumpEntity(next.patch.entity, next.patch.id) : null;
    this.rebuildSnapshot();
    return { record: next, affectedKey };
  }

  /** 收到 POST /api/v1/ops 成功回执：若 store.seq 已追上则立刻收口，否则保留 overlay 等 delta 抵达。 */
  acknowledge(
    opId: string,
    response: HubOpResponse,
    currentSeq: number,
  ): { settled: boolean; affectedKey: string | null } {
    const prev = this.ops.get(opId);
    if (!prev) return { settled: false, affectedKey: null };
    if (currentSeq >= response.seq) {
      const affectedKey = this.removeInternal(opId);
      this.rebuildSnapshot();
      return { settled: true, affectedKey };
    }
    this.ops.set(opId, {
      ...prev,
      status: 'acked',
      settledSeq: response.seq,
      error: undefined,
    });
    this.rebuildSnapshot();
    return { settled: false, affectedKey: null };
  }

  /** 写命令失败：撤除乐观 overlay 还原真源实体，并保留失败记录供界面提示或清理。 */
  fail(opId: string, error: HubApiError): { affectedKey: string | null } {
    const prev = this.ops.get(opId);
    if (!prev) return { affectedKey: null };
    let affectedKey: string | null = null;
    if (prev.patch) {
      this.unlinkEntityOp(prev.patch.entity, prev.patch.id, opId);
      affectedKey = this.bumpEntity(prev.patch.entity, prev.patch.id);
    }
    this.ops.set(opId, {
      ...prev,
      patch: undefined,
      status: 'failed',
      error,
    });
    this.rebuildSnapshot();
    return { affectedKey };
  }

  dismiss(opId: string): { affectedKey: string | null } {
    const affectedKey = this.removeInternal(opId);
    if (affectedKey !== null || this.ops.size !== this.snapshotCache.length) {
      this.rebuildSnapshot();
    }
    return { affectedKey };
  }

  /** 当 WS delta 或 bootstrap 推进游标到 seq 时，自动收口所有已落库的 acked 操作。 */
  reconcileSeq(seq: number): string[] {
    const affected: string[] = [];
    for (const [opId, rec] of this.ops.entries()) {
      if (rec.status === 'acked' && rec.settledSeq !== undefined && rec.settledSeq <= seq) {
        const key = this.removeInternal(opId);
        if (key) affected.push(key);
      }
    }
    if (affected.length > 0 || this.ops.size !== this.snapshotCache.length) {
      this.rebuildSnapshot();
    }
    return affected;
  }

  clear(): string[] {
    const keys = Array.from(this.entityOps.keys());
    for (const key of keys) {
      this.entityOverlayVer.set(key, (this.entityOverlayVer.get(key) ?? 0) + 1);
    }
    this.ops.clear();
    this.entityOps.clear();
    this.rebuildSnapshot();
    return keys;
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
    if (prev.patch) {
      this.unlinkEntityOp(prev.patch.entity, prev.patch.id, opId);
      return this.bumpEntity(prev.patch.entity, prev.patch.id);
    }
    return null;
  }
}

export interface OptimisticStoreTarget {
  getSeq(): number;
  enqueueOp(req: HubOpRequest, options?: { opId?: string; patch?: OptimisticPatch }): InflightOpRecord;
  acknowledgeOp(opId: string, res: HubOpResponse): void;
  failOp(opId: string, error: HubApiError): void;
}

/** 端到端发送幂等写命令：入队乐观叠加 → POST /api/v1/ops → 按回执或错误收口/回滚。 */
export async function executeOptimisticOp(
  store: OptimisticStoreTarget,
  client: Pick<HubClient, 'sendOp'>,
  req: HubOpRequest,
  options?: { opId?: string; patch?: OptimisticPatch; signal?: AbortSignal },
): Promise<HubOpResponse> {
  const record = store.enqueueOp(req, options);
  try {
    const res = await client.sendOp(req, record.opId, options?.signal);
    store.acknowledgeOp(record.opId, res);
    return res;
  } catch (err) {
    const apiError: HubApiError =
      err instanceof HubRequestError
        ? err.apiError
        : {
            code: 'hub_unavailable',
            message: err instanceof Error ? err.message : String(err),
          };
    store.failOp(record.opId, apiError);
    throw err;
  }
}
