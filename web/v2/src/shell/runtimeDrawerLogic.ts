/**
 * 「运行」抽屉纯投影逻辑（零 React / DOM 依赖）：
 * - 汇总真实在跑/排队轮次（active_runs）与长命令/回看/周期记录（timers），支持按话题或按类型分组；
 * - 严格按后端第一步写白名单区分可操作项：在跑轮次可真停（stop target_job_id）、排队轮次可真撤回（stop job_id），
 *   长命令（bg）诚实标明直连服务暂未开放直接停止并保留直达话题入口，绝不伪造端口或日志。
 */
import type { CheckpointEntity, TimerEntity, TopicEntity, TurnEntity } from '@v2/shared';
import { formatObservedModelName } from '../features/topic/composerLogic';
import { describeTurnStatus, extractNumericJobIdFromTurn } from '../features/runtime/onlineDetail';
import { sanitizeEmbeddedPaths } from '../features/runtime/processStreamLogic';

export type RuntimeGroupMode = 'topic' | 'kind';

export interface RuntimeTurnRow {
  readonly kind: 'turn';
  readonly id: string;
  readonly turn: TurnEntity;
  readonly topicId: string;
  readonly topicNumber: number | null;
  readonly topicTitle: string;
  readonly numericJobId: string;
  readonly statusLabel: string;
  readonly statusTone: 'neutral' | 'brand' | 'ok' | 'warn' | 'err';
  readonly category: 'running' | 'queued';
  readonly phaseText: string;
  readonly modelLabel: string | null;
  readonly startedAt: number;
  readonly canStop: boolean;
  readonly canWithdraw: boolean;
}

export interface RuntimeTimerRow {
  readonly kind: 'timer';
  readonly id: string;
  readonly timer: TimerEntity;
  readonly timerKind: TimerEntity['kind'];
  readonly kindLabel: string;
  readonly topicId: string | null;
  readonly topicNumber: number | null;
  readonly topicTitle: string;
  readonly title: string;
  readonly status: string;
  readonly isActive: boolean;
  readonly nextAt: number | null;
}

export type RuntimeEntryRow = RuntimeTurnRow | RuntimeTimerRow;

export interface RuntimeGroupSection {
  readonly id: string;
  readonly title: string;
  readonly topicId: string | null;
  readonly topicNumber: number | null;
  readonly items: readonly RuntimeEntryRow[];
}

export interface RuntimeDrawerModel {
  readonly runningTurnCount: number;
  readonly queuedTurnCount: number;
  readonly bgCount: number;
  readonly revisitScheduleCount: number;
  readonly totalActiveCount: number;
  readonly sections: readonly RuntimeGroupSection[];
}

const ACTIVE_TURN_SET = new Set(['running', 'cancel_requested', 'queued', 'waiting_workspace']);
const ACTIVE_TIMER_STATUS_SET = new Set(['running', 'armed', 'active', 'watching', 'pending']);

export function isTimerRunningOrArmed(timer: Pick<TimerEntity, 'status'>): boolean {
  const s = (timer.status ?? '').trim().toLowerCase();
  return !s || ACTIVE_TIMER_STATUS_SET.has(s);
}

export function describeTimerKindLabel(kind: TimerEntity['kind']): string {
  if (kind === 'bg') return '长命令';
  if (kind === 'revisit') return '到点回来看';
  return '周期任务';
}

export function describeTimerStatusLabel(status: string): string {
  const s = status.trim().toLowerCase();
  if (!s || s === 'running' || s === 'active') return '在做';
  if (s === 'armed' || s === 'watching' || s === 'pending') return '等待触发';
  if (s === 'done' || s === 'finished') return '做完';
  if (s === 'stopped' || s === 'cancelled') return '已停止';
  if (s === 'failed' || s === 'error') return '出错';
  return status.trim();
}

export function buildRuntimeDrawerModel(params: {
  activeRuns: readonly TurnEntity[];
  timers: readonly TimerEntity[];
  topicsById: ReadonlyMap<string, TopicEntity>;
  checkpointsByJobKey: ReadonlyMap<string, CheckpointEntity>;
  groupBy: RuntimeGroupMode;
}): RuntimeDrawerModel {
  const turnRows: RuntimeTurnRow[] = [];
  let runningTurnCount = 0;
  let queuedTurnCount = 0;

  for (const turn of params.activeRuns) {
    if (!ACTIVE_TURN_SET.has(turn.status)) continue;
    const statusInfo = describeTurnStatus(turn);
    if (statusInfo.category !== 'running' && statusInfo.category !== 'queued') continue;
    const topic = params.topicsById.get(turn.topic_id);
    const cp = params.checkpointsByJobKey.get(turn.job_key) ?? turn.checkpoint ?? null;
    const numericJobId = extractNumericJobIdFromTurn(turn);
    const phaseText =
      turn.live_state?.label?.trim() ||
      cp?.phase?.trim() ||
      turn.status_message?.trim() ||
      (statusInfo.category === 'queued' ? '排队等待前序轮次结束' : '正在推进本轮任务');
    const modelLabel = turn.model?.trim() ? formatObservedModelName(turn.model) : null;

    if (statusInfo.category === 'running') runningTurnCount += 1;
    else queuedTurnCount += 1;

    turnRows.push({
      kind: 'turn',
      id: `turn:${turn.id}`,
      turn,
      topicId: turn.topic_id,
      topicNumber: topic?.number ?? null,
      topicTitle: topic?.title?.trim() || (topic?.number ? `T${topic.number}` : turn.topic_id),
      numericJobId,
      statusLabel: statusInfo.label,
      statusTone: statusInfo.tone,
      category: statusInfo.category,
      phaseText,
      modelLabel,
      startedAt: turn.started_at || turn.created_at || 0,
      canStop: statusInfo.category === 'running' && statusInfo.canStop && Boolean(numericJobId),
      canWithdraw: statusInfo.category === 'queued' && statusInfo.canWithdraw && Boolean(numericJobId),
    });
  }

  const timerRows: RuntimeTimerRow[] = [];
  let bgCount = 0;
  let revisitScheduleCount = 0;

  for (const timer of params.timers) {
    const active = isTimerRunningOrArmed(timer);
    if (timer.kind === 'bg') {
      if (active) bgCount += 1;
    } else if (active) {
      revisitScheduleCount += 1;
    }
    const tid = timer.topic_id?.trim() || null;
    const topic = tid ? params.topicsById.get(tid) : undefined;
    timerRows.push({
      kind: 'timer',
      id: `timer:${timer.id}`,
      timer,
      timerKind: timer.kind,
      kindLabel: describeTimerKindLabel(timer.kind),
      topicId: tid,
      topicNumber: topic?.number ?? null,
      topicTitle: topic?.title?.trim() || (topic?.number ? `T${topic.number}` : tid || '全局任务'),
      title: sanitizeEmbeddedPaths(timer.title?.trim() || timer.id),
      status: describeTimerStatusLabel(timer.status || ''),
      isActive: active,
      nextAt: typeof timer.next_at === 'number' && Number.isFinite(timer.next_at) ? timer.next_at : null,
    });
  }

  const sections: RuntimeGroupSection[] = [];

  if (params.groupBy === 'kind') {
    const runningTurns = turnRows.filter((r) => r.category === 'running');
    const queuedTurns = turnRows.filter((r) => r.category === 'queued');
    const bgTimers = timerRows.filter((r) => r.timerKind === 'bg');
    const otherTimers = timerRows.filter((r) => r.timerKind !== 'bg');

    if (runningTurns.length > 0) {
      sections.push({
        id: 'kind:running',
        title: '在做任务',
        topicId: null,
        topicNumber: null,
        items: runningTurns,
      });
    }
    if (bgTimers.length > 0) {
      sections.push({
        id: 'kind:bg',
        title: '后台长命令',
        topicId: null,
        topicNumber: null,
        items: bgTimers,
      });
    }
    if (queuedTurns.length > 0) {
      sections.push({
        id: 'kind:queued',
        title: '排队任务',
        topicId: null,
        topicNumber: null,
        items: queuedTurns,
      });
    }
    if (otherTimers.length > 0) {
      sections.push({
        id: 'kind:timers',
        title: '到点回来看与周期任务',
        topicId: null,
        topicNumber: null,
        items: otherTimers,
      });
    }
  } else {
    const byTopic = new Map<string, RuntimeGroupSection & { items: RuntimeEntryRow[] }>();
    const addToTopic = (
      topicId: string | null,
      topicNumber: number | null,
      topicTitle: string,
      row: RuntimeEntryRow,
    ): void => {
      const key = topicId ? `topic:${topicId}` : 'topic:__global__';
      let sec = byTopic.get(key);
      if (!sec) {
        sec = {
          id: key,
          title: topicId ? topicTitle : '全局周期与后台任务',
          topicId,
          topicNumber,
          items: [],
        };
        byTopic.set(key, sec);
      }
      sec.items.push(row);
    };

    for (const row of turnRows) {
      addToTopic(row.topicId, row.topicNumber, row.topicTitle, row);
    }
    for (const row of timerRows) {
      addToTopic(row.topicId, row.topicNumber, row.topicTitle, row);
    }
    sections.push(...byTopic.values());
  }

  return {
    runningTurnCount,
    queuedTurnCount,
    bgCount,
    revisitScheduleCount,
    totalActiveCount: runningTurnCount + queuedTurnCount + bgCount,
    sections,
  };
}
