import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { OutboxKind, OutboxRequest, OutboxResponse, OutboxStatus, PendingSwitchInfo, RoomResponse, SnapshotResponse, TurnsResponse } from '@shared/api.interface';
import { PLUGIN_READ_ACTIONS } from '@shared/api.interface';
import { fetchOutboxStatus, postOutbox } from '@client/src/api/workbench';
import { MEMORY_KEY, QUOTA_KEY, ROOM_KEY, SCHEDULES_KEY, SETTINGS_KEY, SNAPSHOT_KEY, TIDY_KEY, UPGRADE_KEY, projectKey, turnsKey } from '@client/src/hooks/use-workbench';
import { PLUGINS_INDEX_KEY, pluginDetailKey } from '@client/src/hooks/use-plugins';
import { BROWSER_KEY } from './browserModel';
import { localImage } from './localImageCache';
import {
  buildIntentFromOutbox,
  isAnswerBubbleOp,
  isSharedOp,
  pendingOps,
  scopeLockEnd,
  toOutboxRequest,
  type PendingFile,
  type PendingOp,
} from '@client/src/data/pendingOps';
import { isUnconfirmedPhase, isVerdictPhase } from '@client/src/data/opCore';
import { bindSeenOp, failSeenSent, flushDrafts, getDraft, setDraft } from '@client/src/lib/conv-store';
import { subscribeSyncedAt } from '@client/src/lib/syncMeta';
import { errorText } from './format';
import { AWAITING_CONFIRM_WORD, OP_WAIT_MS, opWords, type OpPhase } from './opWords';
import { ANSWER_FAILURE_TOAST_OPTIONS } from './toastConfig';
import { flushDoneQueueDropRecalls } from './recallState';
import { apartReceiptNotice } from './outsideReply';
import {
  ANY_PROJECT,
  expectation,
  isMemoryPullKey,
  patchedPulls,
  projectsTouched,
  pullId,
  pullPlan,
  QUIET_MS,
  QUIET_WAIT_S,
  SERVER_WAIT_S,
  quietGap,
  settle,
  settleMs,
  shouldUndo,
  trackReceipt,
  type Pull,
  type TrackDeps,
  type TrackResult,
  type View,
} from './opTrack';

const PLUGIN_READ_ACTION_SET = new Set<string>(PLUGIN_READ_ACTIONS);
/** 结果随回执一起返回、页面要拿着数据用的按需拉取操作 */
const RECEIPT_DATA_KINDS = new Set<OutboxKind>(['artifact_fetch', 'steps_fetch', 'note_op', 'share_doc', 'branch_distill']);
/** 已用轻提示告知用户“没有并进去、排在后面单独执行”的 op_id 去重表 */
const apartNoticedOps = new Set<string>();

function notifyApartReceipt(opId: string, kind: OutboxKind, message: string): void {
  const notice: string = apartReceiptNotice(kind, message);
  if (!notice || !opId || apartNoticedOps.has(opId)) return;
  if (apartNoticedOps.size >= 120) apartNoticedOps.clear();
  apartNoticedOps.add(opId);
  toast.message(notice);
}

function isReadPluginOp(body: OutboxRequest): boolean {
  if (body.kind !== 'plugin_op') return false;
  const action = (body.payload as Record<string, unknown> | undefined)?.action;
  return typeof action === 'string' && PLUGIN_READ_ACTION_SET.has(action);
}

/* 发件箱的操作统一从这里发、在这里等回执和拉数据：说法在 opWords.ts，等法和拉数据的节奏在 opTrack.ts，
 * 所有未决意图和待确认发件统一收拢在 data/pendingOps.ts（按 op_id 索引并持久化到 IndexedDB）。 */

// 任意路径（当前等待、切走话题、超时重查或刷新恢复）确认带撤回原文的 queue_drop 变为 done 时，幂等写入原话题草稿
pendingOps.subscribeAll(() => {
  flushDoneQueueDropRecalls(pendingOps, { getDraft, setDraft, flushDrafts });
});

/** 为刚登记的 queue_drop 操作绑定待回填草稿原文，随 pendingOps 持久到 IndexedDB，避免等待期间离开或刷新丢失 */
export function attachQueueDropRecall(opId: string, recallText: string): void {
  const clean: string = recallText.trim();
  if (!opId || !clean) return;
  const cur: PendingOp | undefined = pendingOps.get(opId);
  if (!cur || cur.intent.type !== 'queue_drop') return;
  pendingOps.patch(opId, { intent: { ...cur.intent, recallText: clean } });
}

/** 发一条操作的结果：done、failed 带 Covey 的回执；unsent 是请求没发出去；timeout 是等满了还没回音（操作留在发件箱里等待确认）。
 * settled：回执后拉数据（话题的轮次、快照、预期的新状态）走完了没有；只有 done、failed 有，值是有没有看到预期的新状态 */
export interface OpResult {
  phase: Extract<OpPhase, 'done' | 'failed' | 'unsent' | 'timeout'>;
  message: string;
  /** HTTP 响应状态码（如 400/403/404，供调用方区分服务端拒收与网络断开） */
  status?: number;
  settled?: Promise<boolean>;
  /** 只读按需拉取（如 steps_fetch）随回执返回的数据 */
  data?: OutboxStatus['data'];
}

/* ---------- 跟踪状态统一从 pendingOps 读取（按 op_id 订阅，WeakMap 保证引用稳定） ---------- */

/** sending 发送中，waiting 已发出等回执，done、failed 是 Covey 的回执，timeout 是等满了没回音（等 Covey 确认） */
export interface Tracked {
  opId: string;
  phase: 'sending' | 'waiting' | 'done' | 'failed' | 'timeout';
  message: string;
  settled: boolean;
  at: number;
  awaitingConfirm?: boolean;
}

const trackedCache = new WeakMap<PendingOp, Tracked>();

function toTracked(op: PendingOp | undefined): Tracked | undefined {
  if (!op) return undefined;
  const cached: Tracked | undefined = trackedCache.get(op);
  if (cached) return cached;
  const phase: Tracked['phase'] =
    op.phase === 'awaiting_confirm'
      ? 'timeout'
      : op.phase === 'unsent'
        ? 'failed'
        : op.phase;
  const view: Tracked = {
    opId: op.opId,
    phase,
    message: op.phase === 'unsent' ? (op.error || op.message) : op.message,
    settled: op.settled,
    at: op.doneAt ?? op.createdAt,
    ...(op.phase === 'awaiting_confirm' ? { awaitingConfirm: true } : {}),
  };
  trackedCache.set(op, view);
  return view;
}

const NOOP_UNSUB = (): void => undefined;

/** 不进组件时读一条：有没有跟踪过 */
export const trackedOf = (opId: string): Tracked | undefined => toTracked(pendingOps.get(opId));

/** 一条发出去的操作现在走到哪了（没有跟踪过是 undefined） */
export function useTrackedOp(opId: string | undefined): Tracked | undefined {
  const subscribe = useCallback(
    (cb: () => void) => (opId ? pendingOps.subscribeOp(opId, cb) : NOOP_UNSUB),
    [opId],
  );
  return useSyncExternalStore(
    subscribe,
    () => (opId ? toTracked(pendingOps.get(opId)) : undefined),
    () => (opId ? toTracked(pendingOps.get(opId)) : undefined),
  );
}

/** 订阅某话题下非 say 类的乐观控制意图（stop / answer / dismiss / queue_edit / queue_drop 等） */
const EMPTY_OVERLAY_OPS: readonly PendingOp[] = [];

export function useTopicOverlayOps(topicKey: string): readonly PendingOp[] {
  const subscribe = useCallback(
    (cb: () => void) => (topicKey ? pendingOps.subscribeTopicOverlay(topicKey, cb) : NOOP_UNSUB),
    [topicKey],
  );
  return useSyncExternalStore(
    subscribe,
    () => (topicKey ? pendingOps.topicOverlayOps(topicKey) : EMPTY_OVERLAY_OPS),
    () => (topicKey ? pendingOps.topicOverlayOps(topicKey) : EMPTY_OVERLAY_OPS),
  );
}

/* ---------- 接真请求和缓存 ---------- */

const no = { cancelRefetch: false } as const;

/**
 * 取一份：这份数据有页面在用才取（active），上一次取数还在路上就不取消它（cancelRefetch: false）。
 * 在路上的那次是回执到之前开始的，带回来的可能还是旧的：等它回来再取一次，保证拿到的比这一刻新。
 */
async function pullOf(qc: QueryClient, p: Pull): Promise<void> {
  const key: readonly unknown[] =
    p.t === 'snapshot' ? SNAPSHOT_KEY
    : p.t === 'turns' ? turnsKey(p.key)
    : p.t === 'room' ? ROOM_KEY
    : p.t === 'settings' ? SETTINGS_KEY
    : p.t === 'tidy' ? TIDY_KEY
    : p.t === 'upgrade' ? UPGRADE_KEY
    : p.t === 'quota' ? QUOTA_KEY
    : p.t === 'schedules' ? SCHEDULES_KEY
    : p.t === 'browser' ? BROWSER_KEY
    : p.t === 'plugins' ? PLUGINS_INDEX_KEY
    : p.t === 'plugin_detail' ? pluginDetailKey(p.id)
    // compat(v37 旧记忆页，L1)：Covey 没推 memory:index 时退回旧键 memory、画旧的设置页「记忆」MainMemory；retire when 在用的 Covey 都报到数据约定 ≥ v43（docs/compat.md 版本握手），再预告一个版本后删
    : MEMORY_KEY;
  // 记忆只取 memory:index（和旧键 memory），带 rev 的数据键不取（见 isMemoryPullKey）
  const filters =
    p.t === 'memory'
      ? ({ queryKey: key, type: 'active', predicate: (q: { queryKey: readonly unknown[] }): boolean => isMemoryPullKey(q.queryKey) } as const)
      : ({ queryKey: key, type: 'active' } as const);
  const inflight: boolean = qc.getQueryCache().findAll(filters).some((q) => q.state.fetchStatus === 'fetching');
  await qc.refetchQueries(filters, no);
  if (inflight) await qc.refetchQueries(filters, no);
}

const sleep = (ms: number): Promise<void> => new Promise<void>((r: () => void) => window.setTimeout(r, ms));

function depsFor(qc: QueryClient, body: Pick<OutboxRequest, 'topic_key'>): { deps: TrackDeps; before: Set<string>; prevPending?: PendingSwitchInfo } {
  const turns = (): TurnsResponse | undefined => (body.topic_key ? qc.getQueryData<TurnsResponse>(turnsKey(body.topic_key)) : undefined);
  // 预期的新状态只看有页面在用的轮次：话题页没开着时缓存里那份不会再取，停止的预期照它看就永远是“还在做”，改看快照
  const liveTurns = (): TurnsResponse | undefined =>
    body.topic_key && qc.getQueryCache().find({ queryKey: turnsKey(body.topic_key), type: 'active' }) ? turns() : undefined;
  // 大厅和专项页负责人对话的几份（专项的那份单独缓存，键以 ROOM_KEY 开头）合起来看
  const room = (): RoomResponse | undefined => {
    const all: RoomResponse[] = qc.getQueriesData<RoomResponse>({ queryKey: ROOM_KEY })
      .map(([, d]) => d).filter((d: RoomResponse | undefined): d is RoomResponse => !!d);
    return all.length > 1 ? { ...all[0], turns: all.flatMap((d: RoomResponse) => d.turns) } : all[0];
  };
  const before = new Set<string>([...(turns()?.turns ?? []), ...(room()?.turns ?? [])].map((t: { key: string }) => t.key));
  const prevPending: PendingSwitchInfo | undefined = body.topic_key
    ? (turns()?.topic.config?.pending_switch
      ?? qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)?.topics.find((x) => x.key === body.topic_key)?.config?.pending_switch)
    : undefined;
  return {
    before,
    ...(prevPending ? { prevPending } : {}),
    deps: {
      now: Date.now,
      sleep,
      status: (opId: string, waitSec: number) => fetchOutboxStatus(opId, waitSec),
      pull: (p: Pull) => pullOf(qc, p),
      view: (): View => ({ turns: liveTurns(), room: room(), snap: qc.getQueryData(SNAPSHOT_KEY) }),
    },
  };
}

/** 发起发件箱操作前，把它的意图写进统一 pendingOps 薄层（视图读取前自动叠加，不再直接改写 React Query 缓存）。
 *  已经登记过的（托管档位先抢目标时登记的，见 pendingOps.claimScopeOp）沿用那一条 */
export function registerPendingOp(
  qc: QueryClient,
  body: OutboxRequest,
  phase: 'sending' | 'waiting' = 'sending',
): PendingOp | null {
  const existing: PendingOp | undefined = pendingOps.get(body.op_id);
  if (existing) {
    return phase === 'waiting' ? (pendingOps.apply(body.op_id, 'posted') ?? existing) : existing;
  }
  // 接着等回执（trackOp）时这页已经收掉、换掉了这条：POST 回包、查回执晚到也不重新登记（按现在的时间登记回来，
  // 会把同一目标后发的那条顶掉），只把回执等完交给调用方
  if (phase === 'waiting' && pendingOps.removedHere(body.op_id)) return null;
  const op: PendingOp = pendingOpOf(qc, body, phase);
  pendingOps.upsert(op);
  return op;
}

/** 照发件请求拼出要登记进 pendingOps 的那一条，发起时间取现在；只拼不登记 */
export function pendingOpOf(qc: QueryClient, body: OutboxRequest, phase: 'sending' | 'waiting' = 'sending'): PendingOp {
  const nowMs: number = Date.now();
  const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  const turns: TurnsResponse | undefined = body.topic_key ? qc.getQueryData<TurnsResponse>(turnsKey(body.topic_key)) : undefined;
  const topic = body.topic_key ? (snap?.topics.find((x) => x.key === body.topic_key) ?? turns?.topic) : undefined;
  const answerToken: string = body.kind === 'answer' && typeof body.payload?.token === 'string' ? body.payload.token.trim() : '';
  const question = answerToken
    ? (turns?.question?.token === answerToken ? turns.question : snap?.questions.find((q) => q.token === answerToken))
    : undefined;
  const baseSeq: number = turns?.turns?.length
    ? turns.turns.reduce((m: number, t) => (t.seq > m ? t.seq : m), 0)
    : 0;
  const answerFiles: PendingFile[] | undefined = body.kind === 'answer' && Array.isArray(body.payload?.files)
    ? body.payload.files
        .filter((f: unknown): f is { id?: string; name: string; mime?: string; size?: number } =>
          Boolean(f && typeof f === 'object' && typeof (f as { name?: unknown }).name === 'string'))
        .map((f): PendingFile => {
          const id: string = typeof f.id === 'string' ? f.id.trim() : '';
          const mime: string = typeof f.mime === 'string' && f.mime ? f.mime : 'application/octet-stream';
          const img = id && mime.startsWith('image/') ? localImage(id) ?? {} : {};
          return {
            ...(id ? { id } : {}),
            name: f.name,
            mime,
            ...(typeof f.size === 'number' ? { size: f.size } : {}),
            ...img,
          };
        })
    : undefined;
  const intent = buildIntentFromOutbox(body, {
    topic,
    ...(question ? { question } : {}),
    ...(body.kind === 'answer' ? { includeAnswerBubble: true, baseSeq, ...(answerFiles?.length ? { files: answerFiles } : {}) } : {}),
    nowMs,
  });
  return {
    opId: body.op_id,
    kind: intent.type,
    outboxKind: body.kind,
    ...(body.topic_key ? { topicKey: body.topic_key } : {}),
    ...(body.project_key ? { projectKey: body.project_key } : {}),
    ...(body.topic_key && isAnswerBubbleOp({ intent }) ? { viewKey: body.topic_key } : {}),
    phase,
    message: '',
    createdAt: nowMs,
    updatedAt: nowMs,
    settled: false,
    intent,
  };
}

/** 一条 seen 没成：记进 conv-store 的失败退避（蓝点照样回来，但同一版不马上再发）。
 *  只记这个话题眼下那一次：本页还留着这条（同一话题后发的 seen 会顶掉先发的，opCore.overwriteSlot），
 *  conv-store 里这一版结果绑的也是这个 op_id；被顶掉的旧请求晚到的失败不算 */
function noteSeenFailed(op: PendingOp | undefined): void {
  if (op?.intent.type === 'seen' && op.topicKey && pendingOps.get(op.opId)) failSeenSent(op.topicKey, op.opId);
}

/** 回执拒收时本页已没有这条发言的记录（回显先到被收掉了）：按发件请求补一条拒收的发言 */
function rejectedSayOf(body: OutboxRequest, message: string, nowMs: number): PendingOp {
  return {
    opId: body.op_id,
    kind: 'say',
    outboxKind: 'say',
    ...(body.topic_key ? { topicKey: body.topic_key, viewKey: body.topic_key } : {}),
    phase: 'failed',
    message,
    error: message,
    createdAt: nowMs,
    updatedAt: nowMs,
    settled: true,
    intent: buildIntentFromOutbox(body, { nowMs }),
  };
}

/** 同一 op_id 正在运行中的回执跟踪去重表，避免恢复逻辑与原始调用重复轮询 */
const activeTracks = new Map<string, Promise<OpResult>>();

/**
 * 发成功的操作交给它：登记进统一 pendingOps 薄层并问回执（opTrack.trackReceipt）。
 * - 回执明确 failed：按 shouldUndo 撤销乐观叠加，保留报错信息并按类型提示用户；
 * - 等满 timeout：不静默回滚，转为 awaiting_confirm（展示“等 Covey 确认”），待服务端推回结果或切回前台重查后干净回收；
 * - 回执 done：按 pullPlan 与 settle 拉新数据，由原始服务端数据通过 reconcile 干净回收。
 */
function finalizeTrackedResult(
  qc: QueryClient,
  body: OutboxRequest,
  r: TrackResult,
  o: { gone?: () => boolean; quiet?: boolean } = {},
  preCtx?: ReturnType<typeof depsFor>,
): OpResult {
  const { deps, before, prevPending } = preCtx ?? depsFor(qc, body);
  const latest: PendingOp | undefined = pendingOps.get(body.op_id);
  if (shouldUndo(r.phase, !!o.gone?.())) {
    noteSeenFailed(latest);
    if (!latest && body.kind === 'say') {
      // 旧 Covey 先写历史再校验：回显比回执先到，本页那条已按回显收掉了。补回一条拒收的发言，
      // 残留行才一直认得出是没发出去的（发件箱只带最近几十条，滚过去就认不出了）
      pendingOps.upsert(rejectedSayOf(body, r.message, Date.now()));
    } else {
      pendingOps.apply(body.op_id, 'failed', { message: r.message });
    }
    if (!o.quiet && !o.gone?.() && (body.kind === 'stop' || body.kind === 'answer')) {
      toast.error(opWords('failed', r.message), body.kind === 'answer' ? ANSWER_FAILURE_TOAST_OPTIONS : undefined);
    }
  }
  if (r.phase === 'timeout') {
    // 超时或组件卸载不再静默回滚：转为 awaiting_confirm 保持意图并等待服务端收敛确认；等的时候发件箱那一行已经说了办好或拒收的，照它（opCore.nextPhase）
    pendingOps.apply(body.op_id, 'timeout');
    return { phase: 'timeout', message: '' };
  }
  if (r.phase === 'done') {
    pendingOps.apply(body.op_id, 'done', { message: r.message });
    if (!o.quiet && !o.gone?.()) {
      notifyApartReceipt(body.op_id, body.kind, r.message);
    }
  }
  const turnsActive: boolean = !body.topic_key || !!qc.getQueryCache().find({ queryKey: turnsKey(body.topic_key), type: 'active' });
  const plan = pullPlan(body, turnsActive);
  if (r.patchedItems?.length) {
    const have = new Set<string>(plan.all.map(pullId));
    for (const p of patchedPulls(r.patchedItems, body.topic_key)) if (!have.has(pullId(p))) plan.all.push(p);
  }
  if (r.phase === 'done') {
    for (const k of projectsTouched(body, r.patchedItems)) void qc.invalidateQueries({ queryKey: k === ANY_PROJECT ? ['project'] : projectKey(k), refetchType: 'active' }, no);
  }
  const settled: Promise<boolean> = settle(deps, plan, r, expectation(body, before, r.message, prevPending), settleMs(body.kind, body.payload)).catch(() => false);
  void settled.then(() => {
    pendingOps.patch(body.op_id, { settled: true });
  });
  return { phase: r.phase, message: r.message, settled, ...(r.data ? { data: r.data } : {}) };
}

export function trackOp(
  qc: QueryClient,
  body: OutboxRequest,
  o: { gone?: () => boolean; ms?: number; quiet?: boolean; preCtx?: ReturnType<typeof depsFor> } = {},
): Promise<OpResult> {
  const inflight: Promise<OpResult> | undefined = activeTracks.get(body.op_id);
  if (inflight) return inflight;
  const run = async (): Promise<OpResult> => {
    const ctx = o.preCtx ?? depsFor(qc, body);
    registerPendingOp(qc, body, 'waiting');
    const r = await trackReceipt(ctx.deps, body.op_id, o.quiet
      ? { ms: o.ms ?? QUIET_MS, gone: o.gone, waitSec: QUIET_WAIT_S, gap: quietGap }
      : { ms: o.ms, gone: o.gone });
    return finalizeTrackedResult(qc, body, r, o, ctx);
  };
  const promise: Promise<OpResult> = run().finally(() => {
    if (activeTracks.get(body.op_id) === promise) activeTracks.delete(body.op_id);
  });
  activeTracks.set(body.op_id, promise);
  return promise;
}

/**
 * 不等结果、失败也不打扰的一次性发件（seen）：发前先登记进 pendingOps（侧栏、看板马上变），
 * 仅在请求没发出去或 Covey 明确拒绝时撤销乐观状态；超时进入 awaiting_confirm，不闪回未读蓝点。
 */
export function sendQuiet(qc: QueryClient, body: OutboxRequest): void {
  const op: PendingOp | null = registerPendingOp(qc, body, 'sending');
  if (body.kind === 'seen' && body.topic_key) bindSeenOp(body.topic_key, body.op_id);
  postOutbox(body).then(
    (posted: OutboxResponse) => {
      // 回包晚到时本页已经没有这条了（同一话题后发的 seen 顶掉了它，或对账收掉了）：不再登记、不再跟踪，
      // 不然 trackOp 会把它重新登记进去，按槽位反把新的那条挤掉
      if (!pendingOps.get(body.op_id)) return;
      const trackedBody: OutboxRequest = posted?.op_id && posted.op_id !== body.op_id
        ? { ...body, op_id: posted.op_id }
        : body;
      if (trackedBody.op_id !== body.op_id) {
        pendingOps.migrate(body.op_id, trackedBody.op_id);
        if (body.kind === 'seen' && body.topic_key) bindSeenOp(body.topic_key, trackedBody.op_id, body.op_id);
      }
      pendingOps.apply(trackedBody.op_id, 'posted');
      void trackOp(qc, trackedBody, { quiet: true });
    },
    (e: unknown) => {
      noteSeenFailed(op ?? undefined);
      pendingOps.apply(body.op_id, 'lost', { message: errorText(e) });
    },
  );
}

/** 发出多久以后查无此单才算没送到：再早可能是 POST 还在路上（别的标签页刚记下、刚发） */
export const RESUME_LOST_AFTER_MS = 10_000;
/** 接着等时还没问到网页服务收下这单之前，隔多久再问一次 */
const RESUME_GAP_MS = 1000;

/**
 * 接着等一条之前发出的操作（页面自己记着发件请求和发出时间的，比如战报发飞书：刷新、重新进页面、别的标签页打开、
 * 第一次 POST 报 5xx 或断连这类说不准收没收下的时候，不新发一单，接着等原来那单）。不再 POST，只按原 op_id 问回执：
 * - 办好、拒收直接返回；
 * - 问到网页服务收下了、还排着：交给 trackOp 等到从发出算起满 OP_WAIT_MS；
 * - 查无此单：从发出算起满 RESUME_LOST_AFTER_MS 还查不到才算没送到（unsent，可以重发），之前每次都接着问；
 * - 网络不通、服务出错：接着问，等满 OP_WAIT_MS 按超时（等 Covey 确认）返回。
 * 已经过了等待期限的（刷新前发的）也先问一次：Covey 有结论就照它，没有才按超时。
 */
export async function resumeOp(qc: QueryClient, body: OutboxRequest, sentAt: number): Promise<OpResult> {
  for (let i = 0; ; i += 1) {
    if (i > 0) {
      const left: number = sentAt + OP_WAIT_MS - Date.now();
      if (left <= 0) return { phase: 'timeout', message: '' };
      await sleep(Math.min(RESUME_GAP_MS, left));
    }
    try {
      const status: OutboxStatus = await fetchOutboxStatus(body.op_id, 0);
      if (status.state === 'done' || status.state === 'failed') {
        return { phase: status.state, message: status.message ?? '', ...(status.data ? { data: status.data } : {}) };
      }
      const rest: number = sentAt + OP_WAIT_MS - Date.now();
      return rest > 0 ? trackOp(qc, body, { ms: rest }) : { phase: 'timeout', message: '' };
    } catch (e) {
      if (httpStatusOf(e) === 404 && Date.now() - sentAt >= RESUME_LOST_AFTER_MS) {
        return { phase: 'unsent', message: '请求没送到，可以重新发', status: 404 };
      }
    }
  }
}

/** 发一条操作并等回执；只读 plugin_op 走 POST /api/outbox?wait=5 一跳直返，旧服务端回 state='new' 自动回落轮询 */
export async function sendOp(body: OutboxRequest, qc: QueryClient, onSent?: () => void, gone?: () => boolean, ms?: number): Promise<OpResult> {
  const preCtx = depsFor(qc, body);
  const op: PendingOp | null = registerPendingOp(qc, body, 'sending');
  const waitSec: number = isReadPluginOp(body)
    ? Math.min(SERVER_WAIT_S, Math.max(1, Math.ceil((ms ?? 20_000) / 1000)))
    : 0;
  let posted: OutboxResponse;
  try {
    posted = await postOutbox(body, waitSec);
  } catch (e) {
    const msg: string = errorText(e);
    const status: number | undefined = httpStatusOf(e);
    const cur: PendingOp | undefined = pendingOps.apply(body.op_id, 'lost', { message: msg });
    // 网页服务其实收下了、这页的 POST 才报错：发件箱那一行已经说了办好或拒收的，照 Covey 的结论回，不说没发出去
    if (cur && isVerdictPhase(cur.phase)) return { phase: cur.phase === 'done' ? 'done' : 'failed', message: cur.message };
    noteSeenFailed(op ?? undefined);
    return { phase: 'unsent', message: msg, ...(status !== undefined ? { status } : {}) };
  }
  const trackedBody: OutboxRequest = posted?.op_id && posted.op_id !== body.op_id
    ? { ...body, op_id: posted.op_id }
    : body;
  if (trackedBody.op_id !== body.op_id) pendingOps.migrate(body.op_id, trackedBody.op_id);
  // 按需拉取复用到已回执的旧单时，旧服务端只回 done 不带结果数据：这时不能就此收工，按旧 op_id 再问一次回执把数据取回来
  const missingData: boolean = posted.state === 'done' && posted.data === undefined && RECEIPT_DATA_KINDS.has(body.kind);
  if ((posted.state === 'done' || posted.state === 'failed') && !missingData) {
    onSent?.();
    const direct: TrackResult = {
      phase: posted.state,
      message: posted.message ?? '',
      ...(posted.patched?.items?.length ? { patchedItems: posted.patched.items } : {}),
      ...(posted.patched?.data_rev ? { dataRev: posted.patched.data_rev } : {}),
      ...(posted.data ? { data: posted.data } : {}),
    };
    return finalizeTrackedResult(qc, trackedBody, direct, { gone }, preCtx);
  }
  pendingOps.apply(trackedBody.op_id, 'posted');
  onSent?.();
  return trackOp(qc, trackedBody, { gone, ms, preCtx });
}

/**
 * 发一条操作（POST /api/outbox）：发成功就交给跟踪器等回执、再拉这个话题和快照；结果由 pendingOps 统一托管（useTrackedOp(opId)）。
 * 非 say 操作在 onMutate 立刻登记进 pendingOps，say 操作由 conv-store.addPending 带上附件/baseSeq/viewKey 写入。
 */
export const useSendOutbox = () => {
  const qc: QueryClient = useQueryClient();
  return useMutation<OutboxResponse, Error, OutboxRequest>({
    mutationFn: (body: OutboxRequest) => postOutbox(body),
    retry: false,
    onMutate: (vars: OutboxRequest) => {
      if (vars.kind !== 'say') registerPendingOp(qc, vars, 'sending');
    },
    onError: (e: Error, vars: OutboxRequest) => {
      // 重试沿用原 op_id 遇到 409 说明服务端早已收下该单：转去查回执，不再标成没发出去
      if (httpStatusOf(e) === 409) {
        const cur: PendingOp | null = pendingOps.get(vars.op_id) ?? registerPendingOp(qc, vars, 'waiting');
        if (cur) {
          pendingOps.apply(vars.op_id, 'queued');
          if (cur.error) pendingOps.patch(vars.op_id, { error: undefined, settled: false });
          void recheckSingleOp(qc, pendingOps.get(vars.op_id) ?? cur);
        }
        return;
      }
      if (vars.kind !== 'say') {
        const cur: PendingOp | undefined = pendingOps.get(vars.op_id);
        noteSeenFailed(cur);
        pendingOps.apply(vars.op_id, 'lost', { message: errorText(e) });
      }
    },
    onSuccess: (res: OutboxResponse, vars: OutboxRequest) => {
      const trackedBody: OutboxRequest = res?.op_id && res.op_id !== vars.op_id
        ? { ...vars, op_id: res.op_id }
        : vars;
      if (trackedBody.op_id !== vars.op_id) pendingOps.migrate(vars.op_id, trackedBody.op_id);
      pendingOps.apply(trackedBody.op_id, 'posted');
      void trackOp(qc, trackedBody);
    },
  });
};

/* ---------- 刷新后与切回前台的待确认操作重查（依赖 IndexedDB 恢复的 pendingOps） ---------- */

const rechecking = new Set<string>();

export function httpStatusOf(e: unknown): number | undefined {
  return (e as { response?: { status?: number } } | null)?.response?.status;
}

/** 查回执要等一次网络：回来时这一条还是原来那条才接着处理——还在表里、还是同一次发起（createdAt、目标都对得上）、
 *  还没有结论。等的时候它可能被收掉了、被同一目标后发的操作换掉了（托管档位改了另一档），或别的标签页已经给了结论；
 *  这时什么都不做，尤其不能 trackOp：它会把这条按现在的时间重新登记，反把后发的那条顶掉 */
function stillCurrent(op: PendingOp): boolean {
  const cur: PendingOp | undefined = pendingOps.get(op.opId);
  return Boolean(cur && cur.createdAt === op.createdAt && cur.kind === op.kind && cur.topicKey === op.topicKey
    && cur.projectKey === op.projectKey && isUnconfirmedPhase(cur.phase));
}

async function recheckSingleOp(qc: QueryClient, op: PendingOp): Promise<void> {
  if (activeTracks.has(op.opId) || rechecking.has(op.opId)) return;
  rechecking.add(op.opId);
  try {
    let status: OutboxStatus | null = null;
    let err: unknown = null;
    try {
      status = await fetchOutboxStatus(op.opId, 0);
    } catch (e) {
      err = e;
    }
    // 托管档位：这页可能漏收了别的页的广播（同一目标已经换成后发的一档，或别的页已经有了结论），查到、查不到都先从
    // IndexedDB 补一次再核对。库里记着这条被换掉了的，这里补读时就收掉了，不再照它晚到的回执办（办好、拒收、查无此单都一样）
    if (isSharedOp(op)) await pendingOps.pullShared();
    if (!stillCurrent(op)) return;
    if (!status) {
      // 几个标签页共用的托管档位：这一页查不到结果（查无此单、网络不通、服务出错）不算结束，锁的截止时间没到就保持原样，
      // 也不告诉别的页（发起的那页可能还在等回执，它的 POST 也可能还在路上）；截止时间一到各页自己放开、显示待确认
      if (isSharedOp(op) && Date.now() < scopeLockEnd(op)) return;
      if (httpStatusOf(err) === 404) {
        noteSeenFailed(op);
        const msg: string = op.kind === 'say' ? '刷新前未送达，请重试' : '刷新前请求未送达，请重试';
        pendingOps.apply(op.opId, 'lost', { message: msg });
        if (op.kind !== 'seen' && op.kind !== 'say') {
          toast.error(opWords('unsent', msg), op.kind === 'answer' ? ANSWER_FAILURE_TOAST_OPTIONS : undefined);
        }
        return;
      }
      // 网络暂时不可达：发送中、等回执的转成 awaiting_confirm，等联网或切回前台再查（按现在的阶段判断，查的时候它可能已经有了结论）
      pendingOps.apply(op.opId, 'timeout');
      return;
    }
    const req: OutboxRequest = toOutboxRequest(op);
    if (status.state === 'done') {
      const doneMsg: string = status.message ?? '';
      pendingOps.apply(op.opId, 'done', { message: doneMsg });
      notifyApartReceipt(op.opId, req.kind, doneMsg);
      const turnsActive: boolean = !req.topic_key || !!qc.getQueryCache().find({ queryKey: turnsKey(req.topic_key), type: 'active' });
      const plan = pullPlan(req, turnsActive);
      const pulls: Pull[] = plan.all.length ? plan.all : [{ t: 'snapshot' }];
      await Promise.all(pulls.map((p: Pull) => pullOf(qc, p).catch(() => undefined)));
      pendingOps.patch(op.opId, { settled: true });
      return;
    }
    if (status.state === 'failed') {
      noteSeenFailed(op);
      const msg: string = status.message ?? '';
      pendingOps.apply(op.opId, 'failed', { message: msg });
      if (op.kind !== 'seen' && op.kind !== 'say') {
        toast.error(opWords('failed', msg), op.kind === 'answer' ? ANSWER_FAILURE_TOAST_OPTIONS : undefined);
      }
      return;
    }
    // 仍在发件箱等待执行（state === 'new'）：已经进入“等 Covey 确认”的不再翻回“已发出”或重开 60 秒轮询，
    // 等下一次同步推进或低频复查拿到明确结论；仍在原始等待窗内（或托管档位锁窗内）的才续接 trackOp
    const nowMs: number = Date.now();
    const shared: boolean = isSharedOp(op);
    if (op.phase === 'awaiting_confirm') {
      if (op.error) pendingOps.patch(op.opId, { error: undefined, settled: false });
      return;
    }
    if (!shared && nowMs - op.createdAt >= OP_WAIT_MS) {
      pendingOps.apply(op.opId, 'timeout');
      return;
    }
    pendingOps.apply(op.opId, 'queued');
    if (op.error) pendingOps.patch(op.opId, { error: undefined, settled: false });
    const ms: number = shared
      ? Math.max(OP_WAIT_MS, scopeLockEnd(op) - nowMs)
      : Math.max(1_000, OP_WAIT_MS - (nowMs - op.createdAt));
    void trackOp(qc, req, { quiet: op.kind === 'seen', ms });
  } finally {
    rechecking.delete(op.opId);
  }
}

/** 前台存在“等 Covey 确认”或失联的未确认操作时，低频复查回执的间隔（毫秒） */
export const AWAITING_RECHECK_MS = 10_000;
/** 收到 Covey 新同步（synced_at 前进）时主动复查未确认操作的最小冷却间隔（毫秒） */
export const SYNC_RECHECK_COOLDOWN_MS = 5_000;

function isRecheckableOp(op: PendingOp): boolean {
  return op.phase === 'awaiting_confirm'
    || op.restored === true
    || (op.phase === 'waiting' && !activeTracks.has(op.opId));
}

/** 当前是否存在需要主动复查回执的未确认操作（超时待确认、恢复条目或丢了跟踪器的等待项） */
export function hasRecheckableOps(): boolean {
  for (const op of pendingOps.unconfirmedDurable()) {
    if (isRecheckableOp(op)) return true;
  }
  return false;
}

/** 身份校验通过后调用：把从 IndexedDB 恢复的未确认操作接回回执检查与视图收敛 */
export function resumePendingOps(qc: QueryClient): void {
  for (const op of pendingOps.unconfirmedDurable()) {
    void recheckSingleOp(qc, op);
  }
}

/** 切回前台、恢复联网或 Covey 恢复同步时调用：先从 IndexedDB 补上别的标签页存下的在途操作（托管档位，pendingOps.pullShared），
 *  再重查所有处于 awaiting_confirm、恢复态或未在轮询中的未确认操作 */
export function recheckAwaitingOps(qc: QueryClient): void {
  void pendingOps.pullShared().then(() => {
    for (const op of pendingOps.unconfirmedDurable()) {
      if (isRecheckableOp(op)) {
        void recheckSingleOp(qc, op);
      }
    }
  });
}

/** 前台常驻时监听未确认操作与 Covey 同步恢复：有 awaiting_confirm / 失联等待操作时，
 *  在 synced_at 前进（带冷却）或低频定时器到点时主动复查回执；无待确认操作或切到后台时自动停表零开销 */
export function watchAwaitingOps(qc: QueryClient): () => void {
  let timer: number | undefined;
  let lastAutoAt = 0;
  const visible = (): boolean => typeof document === 'undefined' || document.visibilityState !== 'hidden';
  const stop = (): void => {
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timer = undefined;
    }
  };
  const arm = (): void => {
    if (!visible() || !hasRecheckableOps()) {
      stop();
      return;
    }
    if (timer !== undefined) return;
    timer = window.setTimeout(() => {
      timer = undefined;
      if (!visible() || !hasRecheckableOps()) return;
      lastAutoAt = Date.now();
      recheckAwaitingOps(qc);
      arm();
    }, AWAITING_RECHECK_MS);
  };
  const offOps: () => void = pendingOps.subscribeAll(arm);
  const offSync: () => void = subscribeSyncedAt((syncedAt: string | null) => {
    if (!syncedAt || !visible() || !hasRecheckableOps()) return;
    const nowMs: number = Date.now();
    if (nowMs - lastAutoAt < SYNC_RECHECK_COOLDOWN_MS) return;
    lastAutoAt = nowMs;
    stop();
    recheckAwaitingOps(qc);
    arm();
  });
  const onVis = (): void => {
    if (visible()) arm();
    else stop();
  };
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', onVis);
  }
  arm();
  return () => {
    stop();
    offOps();
    offSync();
    if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
      document.removeEventListener('visibilitychange', onVis);
    }
  };
}

export interface OutboxOp {
  /** 现在走到哪；还没发过是 null */
  phase: OpPhase | null;
  /** Covey 的回执或没发出去的原因 */
  message: string;
  /** 给人看的那一行（超时展示温和的“等 Covey 确认”，其余按 opWords） */
  line: string;
  /** 超时等状态的悬停完整说明 */
  title: string;
  /** 在发或在等回执 */
  busy: boolean;
  /** keep：组件卸了也接着等回执（调用方要回执另记，如 RecoverBits 写在停住的那一轮下面） */
  run: (body: OutboxRequest, keep?: boolean) => Promise<OpResult>;
  reset: () => void;
}

/* 同一件事在页面上有几处按钮（停住的一轮、右栏的总览、看板卡都有“接着做”“不管了”）：点了一处，别处也要锁、也写同一句话。
 * 按 shareKey 共用一份状态；办好、没办成、等确认的状态留 60 秒（Covey 的新状态推回来按钮自己就变了），之后放开。 */
interface Shared {
  phase: OpPhase;
  message: string;
}
const shared = new Map<string, Shared>();
const sharedListeners = new Set<() => void>();
const SHARED_KEEP_MS = 60000;
function putShared(key: string, v: Shared | null): void {
  if (v) shared.set(key, v);
  else shared.delete(key);
  sharedListeners.forEach((l: () => void) => l());
  if (v && v.phase !== 'sending' && v.phase !== 'waiting') {
    window.setTimeout(() => {
      if (shared.get(key) === v) putShared(key, null);
    }, SHARED_KEEP_MS);
  }
}
const useSharedOp = (key: string | undefined): Shared | undefined =>
  useSyncExternalStore(
    (cb: () => void) => {
      sharedListeners.add(cb);
      return () => sharedListeners.delete(cb);
    },
    () => (key ? shared.get(key) : undefined),
  );

/**
 * 一个按钮一条操作：发出去、等回执、办好了拉数据；状态和那句话按 opWords 写，等满超时时温和展示“等 Covey 确认”。
 * shareKey：同一件事在页面上有几处按钮时给同一个 key，它们共用状态（点一处，处处锁住、写同一句话）。
 */
export function useOutboxOp(shareKey?: string): OutboxOp {
  const qc: QueryClient = useQueryClient();
  const [own, setOwn] = useState<Shared | null>(null);
  const common: Shared | undefined = useSharedOp(shareKey);
  const alive = useRef<boolean>(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const put = (p: OpPhase | null, m = ''): void => {
    if (shareKey) {
      putShared(shareKey, p ? { phase: p, message: m } : null);
      return;
    }
    if (!alive.current) return;
    setOwn(p ? { phase: p, message: m } : null);
  };
  const run = async (body: OutboxRequest, keep = false): Promise<OpResult> => {
    put('sending');
    const r: OpResult = await sendOp(body, qc, () => put('waiting'), () => !keep && !shareKey && !alive.current);
    put(r.phase, r.message);
    return r;
  };
  const cur: Shared | null = shareKey ? (common ?? null) : own;
  const phase: OpPhase | null = cur?.phase ?? null;
  const message: string = cur?.message ?? '';
  return {
    phase,
    message,
    line: phase === 'timeout' ? AWAITING_CONFIRM_WORD : phase ? opWords(phase, message) : '',
    title: phase === 'timeout' ? opWords('timeout') : '',
    busy: phase === 'sending' || phase === 'waiting',
    run,
    reset: () => put(null),
  };
}

/**
 * 发一条不属于对话的操作（纠正记忆、停一次协作），等 Covey 的回执，结果用 toast 说：
 * done 写它回的那句，failed 写原因（旧版 Covey 不认这个操作也是这里说），等满了温和提示等 Covey 确认。
 */
export function useSendAndWait(): (body: OutboxRequest, sent: string) => Promise<'done' | 'failed' | 'new'> {
  const qc: QueryClient = useQueryClient();
  return (body: OutboxRequest, sent: string) => sendAndWait(qc, body, sent);
}

async function sendAndWait(qc: QueryClient, body: OutboxRequest, sent: string): Promise<'done' | 'failed' | 'new'> {
  const r: OpResult = await sendOp(body, qc, () => toast.message(sent));
  const line: string = opWords(r.phase, r.message);
  if (r.phase === 'done') {
    toast.success(line);
    return 'done';
  }
  if (r.phase === 'timeout') {
    toast.message(`${AWAITING_CONFIRM_WORD}：${line}`);
    return 'new';
  }
  toast.error(line);
  return 'failed';
}
