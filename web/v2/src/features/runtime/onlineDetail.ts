/**
 * Covey 2.0 在线模式纯视图投影（零演示数据、严格对齐附录 A4 / A5 / A6）：
 * - 任务状态严格按附录 A4 映射，未知状态原样透传绝不映成 done；
 * - 区分补充消息（merged_into_job_id）、撤回排队（never_started）、在跑与终态；
 * - 投影 page_op 生命周期（已收下 → 在办 → 结果）与主进程健康状态。
 */
import type { BridgeStatus, PageOpEntity, TurnEntity } from '@v2/shared';
import { parsePositiveJobId } from './sharedLogic';

export type TurnDisplayCategory =
  | 'queued'
  | 'running'
  | 'supplement'
  | 'withdrawn'
  | 'terminal'
  | 'unknown';

export type BadgeTone = 'neutral' | 'brand' | 'ok' | 'warn' | 'err';

export interface TurnDisplayStatus {
  label: string;
  tone: BadgeTone;
  category: TurnDisplayCategory;
  canStop: boolean;
  canWithdraw: boolean;
  canRetry: boolean;
  isFinishingDelivery: boolean;
  mergedIntoJobId: string | null;
}

/** 从 TurnEntity 提取正整数 job_id 字符串；缺失或非法返回空串，严禁拿 job_key 冒充。 */
export function extractNumericJobIdFromTurn(turn: TurnEntity): string {
  const fromField = parsePositiveJobId(
    typeof turn.job_id === 'string' || typeof turn.job_id === 'number' ? turn.job_id : null,
  );
  if (fromField) return fromField;
  return parsePositiveJobId(turn.id) ?? '';
}

/**
 * 附录 A4 任务状态映射：
 * - queued / waiting_workspace → 排队（可撤回）
 * - running + execution_status === 'done' → 已跑完，正在送
 * - running → 在做（可停止）
 * - cancel_requested → 正在停
 * - cancelled + merged_into_job_id != null → 仅画用户气泡并标“已补充进 #N”
 * - cancelled + never_started === true → 已撤回
 * - cancelled（其余） → 已停（可重试）
 * - waiting_user → 等你
 * - continued → 已由下一轮接着做
 * - done → 做完
 * - failed → 失败（可重试）
 * - interrupted → 中断（可重试）
 * - 其余未知值 → 原样显示，绝不映射成做完
 */
export function describeTurnStatus(turn: TurnEntity): TurnDisplayStatus {
  const raw = typeof turn.status === 'string' ? turn.status.trim() : '';
  const exec = typeof turn.execution_status === 'string' ? turn.execution_status.trim() : '';
  const numericJobId = extractNumericJobIdFromTurn(turn);
  const merged =
    turn.merged_into_job_id !== null &&
    turn.merged_into_job_id !== undefined &&
    String(turn.merged_into_job_id).trim() !== ''
      ? String(turn.merged_into_job_id).trim()
      : null;

  if (raw === 'queued' || raw === 'waiting_workspace') {
    return {
      label: '排队',
      tone: 'neutral',
      category: 'queued',
      canStop: false,
      canWithdraw: Boolean(numericJobId),
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'running') {
    if (exec === 'done') {
      return {
        label: '已跑完，正在送',
        tone: 'ok',
        category: 'running',
        canStop: Boolean(numericJobId),
        canWithdraw: false,
        canRetry: false,
        isFinishingDelivery: true,
        mergedIntoJobId: null,
      };
    }
    return {
      label: '在做',
      tone: 'brand',
      category: 'running',
      canStop: Boolean(numericJobId),
      canWithdraw: false,
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'cancel_requested') {
    return {
      label: '正在停',
      tone: 'warn',
      category: 'running',
      canStop: false,
      canWithdraw: false,
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'cancelled') {
    if (merged) {
      return {
        label: `已补充进 #${merged}`,
        tone: 'neutral',
        category: 'supplement',
        canStop: false,
        canWithdraw: false,
        canRetry: false,
        isFinishingDelivery: false,
        mergedIntoJobId: merged,
      };
    }
    if (turn.never_started === true) {
      return {
        label: '已撤回',
        tone: 'neutral',
        category: 'withdrawn',
        canStop: false,
        canWithdraw: false,
        canRetry: false,
        isFinishingDelivery: false,
        mergedIntoJobId: null,
      };
    }
    return {
      label: '已停',
      tone: 'neutral',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: Boolean(numericJobId),
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'waiting_user') {
    return {
      label: '等你',
      tone: 'warn',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'continued') {
    return {
      label: '已由下一轮接着做',
      tone: 'neutral',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'done') {
    return {
      label: '做完',
      tone: 'ok',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: false,
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'failed') {
    return {
      label: '失败',
      tone: 'err',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: Boolean(numericJobId),
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  if (raw === 'interrupted') {
    return {
      label: '中断',
      tone: 'err',
      category: 'terminal',
      canStop: false,
      canWithdraw: false,
      canRetry: Boolean(numericJobId),
      isFinishingDelivery: false,
      mergedIntoJobId: null,
    };
  }

  return {
    label: raw || '未知状态',
    tone: 'neutral',
    category: 'unknown',
    canStop: false,
    canWithdraw: false,
    canRetry: false,
    isFinishingDelivery: false,
    mergedIntoJobId: null,
  };
}

export interface PageOpView {
  actionLabel: string;
  stateLabel: string;
  tone: BadgeTone;
  canRetryNewOpId: boolean;
  isActive: boolean;
  detail: string;
}

/** 已办完的操作回执仅短时自动展示（秒），超时即自动收起，绝不因携带提示语而永久堆积。 */
export const DONE_PAGE_OP_VISIBLE_SEC = 8 as const;

/** 同屏最多保留的已办完回执条数；活跃条及失败/超时/不确定条不受此限制，始终保留供用户处理。 */
export const MAX_VISIBLE_DONE_PAGE_OPS = 2 as const;

export interface VisiblePageOpsSelection {
  readonly items: readonly PageOpEntity[];
  readonly collapsedDoneCount: number;
  readonly nextExpiryAtSec: number | null;
}

export function getPageOpRefTimeSec(op: PageOpEntity): number {
  return op.finished_at ?? op.updated_at ?? op.created_at;
}

/**
 * 计算当前应展示的话题级 page_op 回执：
 * - 非 done 条目（accepted / running / failed / expired / uncertain 等）全部保留，不被上限吞掉；
 * - done 条目无论是否携带 message 均按 doneTtlSec 短时自动消失，且同屏仅保留最新 maxDoneVisible 条；
 * - 返回最近一条可见 done 回执的过期时间戳，供视图精准安排下一次定时收起。
 */
export function selectVisiblePageOps(
  ops: readonly PageOpEntity[],
  dismissedIds: ReadonlySet<string>,
  nowSec: number,
  options?: {
    readonly doneTtlSec?: number;
    readonly maxDoneVisible?: number;
  },
): VisiblePageOpsSelection {
  const doneTtlSec = Math.max(1, options?.doneTtlSec ?? DONE_PAGE_OP_VISIBLE_SEC);
  const maxDoneVisible = Math.max(0, options?.maxDoneVisible ?? MAX_VISIBLE_DONE_PAGE_OPS);

  const freshDone: Array<{ op: PageOpEntity; idx: number; refAt: number }> = [];
  const keptNonDoneIdx = new Set<number>();

  for (let idx = 0; idx < ops.length; idx += 1) {
    const op = ops[idx];
    if (dismissedIds.has(op.id)) continue;
    if (op.state === 'done') {
      const refAt = getPageOpRefTimeSec(op);
      if (nowSec - refAt < doneTtlSec) {
        freshDone.push({ op, idx, refAt });
      }
    } else {
      keptNonDoneIdx.add(idx);
    }
  }

  let keptDone = freshDone;
  let collapsedDoneCount = 0;
  if (freshDone.length > maxDoneVisible) {
    const ranked = freshDone.slice().sort((a, b) => {
      if (b.refAt !== a.refAt) return b.refAt - a.refAt;
      const bn = typeof b.op.n === 'number' ? b.op.n : 0;
      const an = typeof a.op.n === 'number' ? a.op.n : 0;
      if (bn !== an) return bn - an;
      return b.idx - a.idx;
    });
    keptDone = ranked.slice(0, maxDoneVisible);
    collapsedDoneCount = freshDone.length - keptDone.length;
  }

  const keptDoneIdx = new Set<number>(keptDone.map((entry) => entry.idx));
  const items: PageOpEntity[] = [];
  for (let idx = 0; idx < ops.length; idx += 1) {
    if (keptNonDoneIdx.has(idx) || keptDoneIdx.has(idx)) {
      items.push(ops[idx]);
    }
  }

  let nextExpiryAtSec: number | null = null;
  for (const entry of freshDone) {
    const exp = entry.refAt + doneTtlSec;
    if (nextExpiryAtSec === null || exp < nextExpiryAtSec) {
      nextExpiryAtSec = exp;
    }
  }

  return { items, collapsedDoneCount, nextExpiryAtSec };
}

export function describePageOpAction(kind: string, payload: Record<string, unknown>): string {
  if (kind === 'say') {
    return payload.delivery === 'queue' ? '排队发话' : '发话';
  }
  if (kind === 'stop') {
    return payload.job_id ? '撤回排队' : '停止任务';
  }
  if (kind === 'recover') {
    return '重试任务';
  }
  if (kind === 'answer') {
    if (payload.delegate === true) return '交给你定';
    if (payload.aside === true) return '暂不处理';
    if (payload.restore === true) return '撤销不处理';
    if (payload.hold_auto === true) return '暂停自动推进';
    if (payload.stop_auto === true) return '停止自动续跑';
    if (payload.override_auto === true) return '改选问题卡';
    if (payload.skip === true) return '只发补充说明';
    return '提交回答';
  }
  return kind || '操作';
}

export function describePageOp(op: PageOpEntity, bridgeOffline = false): PageOpView {
  const actionLabel = describePageOpAction(op.kind, op.payload ?? {});
  const msg = typeof op.message === 'string' && op.message.trim() ? op.message.trim() : '';

  switch (op.state) {
    case 'accepted': {
      // 停在跑的任务由直连服务直接通知任务进程，不等主进程；撤回排队的消息（带 job_id）仍要等它。
      const offlineDetail =
        op.kind === 'stop' && op.payload?.target_job_id
          ? '在跑的任务会直接停下，主进程恢复后收尾'
          : '主进程离线，恢复后立即办理';
      return {
        actionLabel,
        stateLabel: '已收下',
        tone: bridgeOffline ? 'warn' : 'brand',
        canRetryNewOpId: false,
        isActive: true,
        detail: msg || (bridgeOffline ? offlineDetail : '等待主进程取件办理'),
      };
    }
    case 'running':
      return {
        actionLabel,
        stateLabel: '在办',
        tone: 'brand',
        canRetryNewOpId: false,
        isActive: true,
        detail: msg || '主进程正在办理',
      };
    case 'done':
      return {
        actionLabel,
        stateLabel: '已办完',
        tone: 'ok',
        canRetryNewOpId: false,
        isActive: false,
        detail: msg,
      };
    case 'failed':
      return {
        actionLabel,
        stateLabel: '未办成',
        tone: 'err',
        canRetryNewOpId: true,
        isActive: false,
        detail: msg || '主进程执行失败，可换新编号重试',
      };
    case 'expired':
      return {
        actionLabel,
        stateLabel: '已超时作废',
        tone: 'warn',
        canRetryNewOpId: true,
        isActive: false,
        detail: msg || '超过 10 分钟未被办理，已自动作废，请重新发送',
      };
    case 'uncertain':
      return {
        actionLabel,
        stateLabel: '结果不确定',
        tone: 'warn',
        canRetryNewOpId: false,
        isActive: false,
        detail: msg || '主进程办理期间发生重启，请先核对当前状态或前往飞书确认，避免重复操作',
      };
    default:
      return {
        actionLabel,
        stateLabel: String(op.state || '未知'),
        tone: 'neutral',
        canRetryNewOpId: false,
        isActive: false,
        detail: msg,
      };
  }
}

export interface BridgeHealthEvaluation {
  level: 'ok' | 'degraded' | 'offline' | 'stale';
  offlineSec: number | null;
  message: string | null;
}

export const BRIDGE_OFFLINE_THRESHOLD_SEC = 30 as const;
export const BRIDGE_STALE_THRESHOLD_SEC = 600 as const;

export function evaluateBridgeHealth(
  bridge: BridgeStatus | null | undefined,
  nowSec: number = Math.floor(Date.now() / 1000),
): BridgeHealthEvaluation {
  if (!bridge) {
    return { level: 'ok', offlineSec: null, message: null };
  }
  const hasAt = typeof bridge.at === 'number' && Number.isFinite(bridge.at) && bridge.at > 0;
  const hasCopy =
    typeof bridge.copy_ok_at === 'number' &&
    Number.isFinite(bridge.copy_ok_at) &&
    bridge.copy_ok_at > 0;

  let refTs: number | null = null;
  if (hasAt && hasCopy) {
    refTs = Math.min(bridge.at as number, bridge.copy_ok_at as number);
  } else if (hasCopy) {
    refTs = bridge.copy_ok_at as number;
  } else if (hasAt) {
    refTs = bridge.at as number;
  }

  const ageSec = refTs !== null ? Math.max(0, Math.floor(nowSec - refTs)) : null;
  const isOffline = !bridge.online || (ageSec !== null && ageSec > BRIDGE_OFFLINE_THRESHOLD_SEC);

  if (isOffline) {
    if (ageSec !== null && ageSec > BRIDGE_STALE_THRESHOLD_SEC) {
      return {
        level: 'stale',
        offlineSec: ageSec,
        message: '主进程离线已超过 10 分钟，当前画面数据可能过期。在跑的任务仍能停下，其他操作提交后会继续排队，也可前往旧页面核对。',
      };
    }
    return {
      level: 'offline',
      offlineSec: ageSec,
      message: '主进程正在重启或暂未响应。在跑的任务仍能停下，发话与答题会先收下排队，恢复后立即办理。',
    };
  }

  if (bridge.reconcile_degraded === true) {
    return {
      level: 'degraded',
      offlineSec: 0,
      message: '副本对账当前处于退避状态，部分历史记录同步可能偏慢。',
    };
  }

  return { level: 'ok', offlineSec: 0, message: null };
}

/** 步骤保留期为 24 小时，超过后空步骤列表提示去旧页面看完整历史。 */
export const TURN_STEPS_RETENTION_SEC = 24 * 3600;

export function isTurnStepsLikelyPurged(
  turn: TurnEntity,
  nowSec: number = Math.floor(Date.now() / 1000),
): boolean {
  const finished = turn.finished_at;
  if (typeof finished !== 'number' || !Number.isFinite(finished) || finished <= 0) return false;
  return nowSec - finished >= TURN_STEPS_RETENTION_SEC;
}
