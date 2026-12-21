/**
 * 7 态运行详情纯函数与章节折叠规则：
 * 兼容共享协议 TurnLiveStage 与过程细化阶段键，统一三角色（话题 / 负责人 / 管家）计时与静默提醒口径。
 */
import type { TurnLiveStage, TurnLiveState, TurnStepEntity } from '@v2/shared';

export type ExtendedLiveStage =
  | TurnLiveStage
  | 'preparing'
  | 'reasoning'
  | 'running_tool'
  | 'waiting_command'
  | 'stopping';

export interface LiveStageMeta {
  key: ExtendedLiveStage;
  label: string;
  shortLabel: string;
  tone: 'neutral' | 'brand' | 'ok' | 'warn' | 'err';
  isTerminal?: boolean;
}

export const DEFAULT_EXPANDED_CHAPTERS = 3 as const;

const STAGE_TABLE: Record<ExtendedLiveStage, LiveStageMeta> = {
  queued: {
    key: 'queued',
    label: '排队等待开工',
    shortLabel: '排队',
    tone: 'neutral',
  },
  preparing: {
    key: 'preparing',
    label: '准备上下文与环境',
    shortLabel: '准备中',
    tone: 'brand',
  },
  starting: {
    key: 'starting',
    label: '准备上下文与环境',
    shortLabel: '启动中',
    tone: 'brand',
  },
  waiting_model: {
    key: 'waiting_model',
    label: '已提交给模型，等待首个输出',
    shortLabel: '等首包',
    tone: 'brand',
  },
  reasoning: {
    key: 'reasoning',
    label: '模型思考中',
    shortLabel: '思考中',
    tone: 'brand',
  },
  streaming: {
    key: 'streaming',
    label: '正在生成回复',
    shortLabel: '输出中',
    tone: 'brand',
  },
  tool_running: {
    key: 'tool_running',
    label: '执行步骤中',
    shortLabel: '执行步骤',
    tone: 'brand',
  },
  running_tool: {
    key: 'running_tool',
    label: '执行步骤中',
    shortLabel: '执行步骤',
    tone: 'brand',
  },
  waiting_command: {
    key: 'waiting_command',
    label: '等待命令跑完',
    shortLabel: '等命令',
    tone: 'warn',
  },
  waiting_user: {
    key: 'waiting_user',
    label: '等你确认或回复',
    shortLabel: '等你',
    tone: 'warn',
  },
  settling: {
    key: 'settling',
    label: '正在整理并保存结果',
    shortLabel: '整理中',
    tone: 'ok',
  },
  stopping: {
    key: 'stopping',
    label: '正在停止本轮',
    shortLabel: '正在停',
    tone: 'warn',
  },
};

export function getLiveStageMeta(stage: string | undefined | null): LiveStageMeta {
  if (stage && Object.hasOwn(STAGE_TABLE, stage)) {
    return STAGE_TABLE[stage as ExtendedLiveStage];
  }
  return STAGE_TABLE.waiting_model;
}

export function formatDurationSeconds(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(Number.isFinite(totalSeconds) ? totalSeconds : 0));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = safe % 60;
  if (hours > 0) {
    return `${hours} 小时 ${minutes} 分`;
  }
  if (minutes > 0) {
    return `${minutes} 分 ${seconds} 秒`;
  }
  return `${seconds} 秒`;
}

export function formatRelativeTime(unixSeconds: number, nowSec: number = Math.floor(Date.now() / 1000)): string {
  const diff = Math.max(0, Math.floor(nowSec - unixSeconds));
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86_400) return `${Math.floor(diff / 3600)} 小时前`;
  const days = Math.floor(diff / 86_400);
  if (days < 30) return `${days} 天前`;
  const d = new Date(unixSeconds * 1000);
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  return `${mm}-${dd}`;
}

export interface LiveSilenceInfo {
  elapsedSec: number;
  stageElapsedSec: number;
  silentSec: number;
  isQuietWarn: boolean;
  autoStopRemainingSec: number | null;
  quietHint: string | null;
}

export function computeLiveSilence(
  live: (TurnLiveState & { last_activity_at?: number }) | null | undefined,
  startedAtSec: number,
  nowSec: number = Math.floor(Date.now() / 1000),
): LiveSilenceInfo {
  const start = live?.started_at ?? startedAtSec;
  const stageSince = live?.stage_since ?? start;
  const lastActivity = live?.last_activity_at ?? stageSince;
  const elapsedSec = Math.max(0, Math.floor(nowSec - start));
  const stageElapsedSec = Math.max(0, Math.floor(nowSec - stageSince));
  const silentSec = Math.max(0, Math.floor(nowSec - lastActivity));

  const warnThreshold = live?.quiet_warn_seconds ?? 180;
  const autoStopThreshold = live?.auto_stop_seconds ?? null;
  const isQuietWarn = warnThreshold > 0 && silentSec >= warnThreshold;
  const autoStopRemainingSec =
    autoStopThreshold && autoStopThreshold > 0
      ? Math.max(0, Math.floor(autoStopThreshold - silentSec))
      : null;

  let quietHint: string | null = null;
  if (isQuietWarn) {
    const mins = Math.max(1, Math.floor(silentSec / 60));
    if (autoStopRemainingSec !== null) {
      quietHint = `已静默 ${mins} 分钟，预计 ${formatDurationSeconds(autoStopRemainingSec)} 后自动止损，可随时手动停止`;
    } else {
      quietHint = `已静默 ${mins} 分钟，长时间无输出时可手动停止或检查命令`;
    }
  }

  return {
    elapsedSec,
    stageElapsedSec,
    silentSec,
    isQuietWarn,
    autoStopRemainingSec,
    quietHint,
  };
}

export interface ProcessChapter {
  id: string;
  title: string;
  status: 'running' | 'done' | 'failed';
  steps: readonly TurnStepEntity[];
}

/** 将扁平步骤归组为章节，供三角色统一默认展开最近 3 章。 */
export function groupStepsIntoChapters(steps: readonly TurnStepEntity[]): ProcessChapter[] {
  if (steps.length === 0) return [];
  const chapters: ProcessChapter[] = [];
  let current: { id: string; title: string; steps: TurnStepEntity[] } | null = null;

  for (const step of steps) {
    const rawTitle =
      typeof step.payload.title === 'string' && step.payload.title.trim()
        ? step.payload.title.trim()
        : typeof step.payload.name === 'string' && step.payload.name.trim()
          ? step.payload.name.trim()
          : `步骤 #${step.step_seq}`;

    if (step.kind === 'stage' || !current) {
      current = {
        id: `ch-${step.step_seq}`,
        title: step.kind === 'stage' ? rawTitle : '执行步骤',
        steps: [step],
      };
      chapters.push({
        id: current.id,
        title: current.title,
        status: step.status,
        steps: current.steps,
      });
    } else {
      current.steps.push(step);
      const tail = chapters[chapters.length - 1];
      if (tail) {
        if (current.steps.some((s) => s.status === 'failed')) {
          tail.status = 'failed';
        } else if (current.steps.some((s) => s.status === 'running')) {
          tail.status = 'running';
        } else {
          tail.status = 'done';
        }
      }
    }
  }

  return chapters;
}

/** 三角色统一：按最新 3 章切分早期折叠章与默认展开章。 */
export function splitRecentChapters(
  chapters: readonly ProcessChapter[],
  keepRecent: number = DEFAULT_EXPANDED_CHAPTERS,
): { earlier: readonly ProcessChapter[]; recent: readonly ProcessChapter[] } {
  if (chapters.length <= keepRecent) {
    return { earlier: [], recent: chapters };
  }
  return {
    earlier: chapters.slice(0, chapters.length - keepRecent),
    recent: chapters.slice(chapters.length - keepRecent),
  };
}
