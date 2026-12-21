/**
 * 三角色统一过程卡（ProcessCard）：
 * - 普通话题、专项负责人与管家共享一套 7 态实时渲染，运行中永不退化为裸“••• 在做…”；
 * - 1 秒计时下沉至独立叶组件（不触发章节列表每秒重绘，0 运行零定时器），停钮带防双击禁用态；
 * - 默认展开最近 3 章；正常自动调度折为 1 行 [调度]，含异常/超时/失败章节的调度轮绝不折成做完。
 */
import * as React from 'react';
import {
  AlertTriangle,
  Check,
  ChevronRight,
  Clock,
  Loader2,
  RotateCcw,
  Square,
  Wrench,
  XCircle,
} from 'lucide-react';
import type { TurnLiveState } from '@v2/shared';
import { useTurnLive, useTurnSteps } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { useSharedSecondClock } from './clock';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
  groupStepsIntoChapters,
  splitRecentChapters,
  type ProcessChapter,
} from './liveStages';
import type { ConversationTurnDetail } from './types';
import { useIsStopping } from './WorkspaceContext';

const ChapterRow = React.memo(function ChapterRow({
  chapter,
  defaultOpen,
}: {
  chapter: ProcessChapter;
  defaultOpen: boolean;
}): React.ReactElement {
  const [open, setOpen] = React.useState(defaultOpen);
  return (
    <div className="rounded-ctl border border-line bg-page/70">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="v2-focus flex min-h-8 w-full cursor-pointer items-center gap-2 border-0 bg-transparent px-2.5 py-1.5 text-left text-[12px] font-medium text-ink pointer-coarse:min-h-(--v2-hit)"
      >
        <ChevronRight
          className={cn(
            'size-3.5 shrink-0 text-ink-3 transition-transform duration-(--v2-dur-color)',
            open && 'rotate-90',
          )}
        />
        {chapter.status === 'running' ? (
          <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" />
        ) : chapter.status === 'failed' ? (
          <XCircle className="size-3.5 shrink-0 text-err-ink" />
        ) : (
          <Check className="size-3.5 shrink-0 text-ok-ink" />
        )}
        <span className="min-w-0 flex-1 truncate">{chapter.title}</span>
        <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
          {chapter.steps.length} 步
        </span>
      </button>
      {open ? (
        <ul className="m-0 flex list-none flex-col gap-1 border-t border-line px-3 py-2 text-[12px] text-ink-2">
          {chapter.steps.map((step) => {
            const label =
              typeof step.payload.name === 'string' && step.payload.name
                ? step.payload.name
                : typeof step.payload.title === 'string' && step.payload.title
                  ? step.payload.title
                  : `步骤 #${step.step_seq}`;
            return (
              <li key={step.step_seq} className="flex items-start gap-2">
                <Wrench className="mt-0.5 size-3 shrink-0 text-ink-3" />
                <span className="min-w-0 flex-1 break-words">{label}</span>
                <span className="shrink-0 text-[11px] text-ink-3">
                  {step.status === 'running'
                    ? '在做'
                    : step.status === 'failed'
                      ? '出错'
                      : '做完'}
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
});

/** 独立叶级 1 秒秒表与静默预警区：仅自身每秒刷新，不联动重绘外层过程卡与章节列表。 */
function RunningHeaderAndSilence({
  turn,
  effectiveLive,
  onStop,
  onOpenRuntime,
}: {
  turn: ConversationTurnDetail;
  effectiveLive: (TurnLiveState & { last_activity_at?: number }) | null;
  onStop?: (jobId: string, jobKey: string) => void;
  onOpenRuntime?: () => void;
}): React.ReactElement {
  const nowSec = useSharedSecondClock(true);
  const stopKey = turn.jobId || turn.jobKey || turn.topicId;
  const stopping = useIsStopping(stopKey);
  const stageMeta = getLiveStageMeta(effectiveLive?.stage ?? turn.status);
  const silence = computeLiveSilence(effectiveLive, turn.startedAt, nowSec);

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <Badge tone={silence.isQuietWarn ? 'warn' : stageMeta.tone}>
            <Loader2 className="v2-spin size-3" />
            <span>{stageMeta.shortLabel}</span>
          </Badge>
          {turn.trackLabel ? <Badge tone="neutral">{turn.trackLabel}</Badge> : null}
          <span className="min-w-0 text-[13px] font-medium text-ink">
            {effectiveLive?.label || stageMeta.label}
          </span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-3 tabular-nums">
            <Clock className="size-3.5" />
            <span>已跑 {formatDurationSeconds(silence.elapsedSec)}</span>
          </span>
          {onOpenRuntime ? (
            <Button variant="quiet" size="sm" onClick={onOpenRuntime}>
              详情
            </Button>
          ) : null}
          {onStop ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={stopping}
              data-stop-job={turn.jobId}
              onClick={() => onStop(turn.jobId, turn.jobKey)}
            >
              <Square className="size-3 fill-current" />
              <span>{stopping ? '正在停…' : '停止'}</span>
            </Button>
          ) : null}
        </div>
      </div>

      {silence.quietHint ? (
        <div className="flex items-start gap-2 rounded-ctl border border-warn-line bg-warn-tint px-3 py-2 text-[12px] text-warn-ink">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <span>{silence.quietHint}</span>
        </div>
      ) : null}
    </>
  );
}

export interface ProcessCardProps {
  turn: ConversationTurnDetail;
  onStop?: (jobId: string, jobKey: string) => void;
  onRetry?: (turn: ConversationTurnDetail) => void;
  retrying?: boolean;
  onOpenRuntime?: () => void;
}

export function ProcessCard({
  turn,
  onStop,
  onRetry,
  retrying = false,
  onOpenRuntime,
}: ProcessCardProps): React.ReactElement | null {
  const storeLive = useTurnLive(turn.jobKey);
  const storeSteps = useTurnSteps(turn.jobKey);
  const isRunning = turn.status === 'running' || turn.status === 'queued';

  const effectiveLive = storeLive?.live_state ?? turn.liveState ?? null;
  const steps = storeSteps.length > 0 ? storeSteps : (turn.steps ?? []);
  const chapters = React.useMemo(() => groupStepsIntoChapters(steps), [steps]);
  const { earlier, recent } = React.useMemo(() => splitRecentChapters(chapters), [chapters]);

  const [showEarlier, setShowEarlier] = React.useState(false);
  const [wakeExpanded, setWakeExpanded] = React.useState(false);
  const [historyOpen, setHistoryOpen] = React.useState(false);

  // 1) 运行中轮次：一律展示轻量实时过程卡，永不退化为裸“••• 在做…”
  if (isRunning) {
    const hasSteps = chapters.length > 0;
    return (
      <div
        data-process-card="running"
        data-job-id={turn.jobId}
        className="flex flex-col gap-2.5 rounded-card border border-line-strong bg-surface p-3"
      >
        <RunningHeaderAndSilence
          turn={turn}
          effectiveLive={effectiveLive}
          onStop={onStop}
          onOpenRuntime={onOpenRuntime}
        />

        {hasSteps ? (
          <div className="flex flex-col gap-1.5">
            {earlier.length > 0 ? (
              <button
                type="button"
                onClick={() => setShowEarlier((v) => !v)}
                className="v2-focus self-start rounded-chip border border-line bg-page px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
              >
                {showEarlier ? '收起更早章节' : `展开更早 ${earlier.length} 章`}
              </button>
            ) : null}
            {showEarlier
              ? earlier.map((ch) => <ChapterRow key={ch.id} chapter={ch} defaultOpen={false} />)
              : null}
            {recent.map((ch) => (
              <ChapterRow key={ch.id} chapter={ch} defaultOpen />
            ))}
          </div>
        ) : null}
      </div>
    );
  }

  // 2) 负责人自动调度轮：任何异常/停住/卡住/等你/含出错章节绝不折成做完，必须外显原因与真实重试
  if (turn.isWakeTurn) {
    const hasFailedChapter = chapters.some((ch) => ch.status === 'failed');
    const isFailed =
      turn.status === 'stopped' ||
      turn.status === 'cancelled' ||
      turn.status === 'stuck' ||
      turn.status === 'waiting' ||
      Boolean(turn.failureReason) ||
      hasFailedChapter;
    if (isFailed) {
      const badgeText =
        turn.status === 'cancelled'
          ? '已停止'
          : turn.status === 'stuck'
            ? '可能卡住'
            : turn.status === 'waiting'
              ? '等你'
              : '停住了';
      return (
        <div
          data-wake-failed="true"
          className="flex flex-col gap-2.5 rounded-card border border-err-line bg-surface p-3.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={turn.status === 'waiting' || turn.status === 'stuck' ? 'warn' : 'err'}>
                {badgeText}
              </Badge>
              <span className="text-[13px] font-semibold text-ink">
                自动调度未跑通：{turn.wakeTitle || '定时调度轮'}
              </span>
            </div>
            {onRetry ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={retrying}
                onClick={() => onRetry(turn)}
              >
                <RotateCcw className={cn('size-3.5', retrying && 'v2-spin')} />
                <span>{retrying ? '重试中…' : '重试'}</span>
              </Button>
            ) : null}
          </div>
          {turn.failureReason ? (
            <p className="m-0 rounded-ctl border border-err-line bg-err-tint px-3 py-2 text-[12px] text-err-ink">
              {turn.failureReason}
            </p>
          ) : null}
          {turn.text ? (
            <p className="m-0 text-[13px] text-ink-2">
              <TopicText text={turn.text} />
            </p>
          ) : null}
          {turn.metrics ? (
            <div className="v2-meta-row text-[12px] text-ink-3">
              <span>{turn.metrics.modelLabel}</span>
              <span>用时 {formatDurationSeconds(turn.metrics.elapsedSec)}</span>
              {turn.metrics.memoryNotes && turn.metrics.memoryNotes.length > 0 ? (
                <span>已带记忆 {turn.metrics.memoryNotes.length} 条</span>
              ) : null}
            </div>
          ) : null}
        </div>
      );
    }

    return (
      <div
        data-wake-collapsed={!wakeExpanded ? 'true' : 'false'}
        className="rounded-ctl border border-line bg-surface"
      >
        <button
          type="button"
          aria-expanded={wakeExpanded}
          onClick={() => setWakeExpanded((v) => !v)}
          className="v2-focus flex min-h-9 w-full cursor-pointer items-center gap-2 border-0 bg-transparent px-3 py-1.5 text-left text-[13px] text-ink-2 hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
        >
          <ChevronRight
            className={cn(
              'size-3.5 shrink-0 text-ink-3 transition-transform duration-(--v2-dur-color)',
              wakeExpanded && 'rotate-90',
            )}
          />
          <Badge tone="neutral">调度</Badge>
          <span className="min-w-0 flex-1 truncate text-ink">
            {turn.wakeTitle || '自动调度已更新进展'}
          </span>
          {turn.metrics ? (
            <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
              {formatDurationSeconds(turn.metrics.elapsedSec)}
            </span>
          ) : null}
        </button>
        {wakeExpanded ? (
          <div className="flex flex-col gap-2.5 border-t border-line px-3.5 py-3">
            {turn.text ? (
              <div className="text-[13px] leading-relaxed text-ink">
                <TopicText text={turn.text} />
              </div>
            ) : null}
            {chapters.map((ch) => (
              <ChapterRow key={ch.id} chapter={ch} defaultOpen={false} />
            ))}
            {turn.metrics ? (
              <div className="v2-meta-row text-[12px] text-ink-3">
                <span>{turn.metrics.modelLabel}</span>
                <span>用时 {formatDurationSeconds(turn.metrics.elapsedSec)}</span>
                {turn.metrics.cacheHitPct !== undefined ? (
                  <span>缓存命中 {turn.metrics.cacheHitPct}%</span>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  // 3) 历史做完或无声失败过程：非唤醒无声失败（stopped/cancelled/stuck/章节失败）绝不静默返回 null
  const isSilentFailure =
    turn.status === 'stopped' ||
    turn.status === 'cancelled' ||
    turn.status === 'stuck' ||
    Boolean(turn.failureReason) ||
    chapters.some((ch) => ch.status === 'failed');

  if (chapters.length === 0 && !isSilentFailure) return null;

  const failureDisplay =
    turn.failureReason ||
    (turn.status === 'cancelled'
      ? '本次执行已停止'
      : turn.status === 'stuck'
        ? '执行异常中断'
        : '本次执行已停住');

  return (
    <div className="flex flex-col gap-2">
      {isSilentFailure ? (
        <div
          data-process-failure="true"
          className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-err-line bg-err-tint px-3 py-2 text-[12px] text-err-ink"
        >
          <span>停住了：{failureDisplay}</span>
          {onRetry ? (
            <Button variant="secondary" size="sm" disabled={retrying} onClick={() => onRetry(turn)}>
              <RotateCcw className={cn('size-3.5', retrying && 'v2-spin')} />
              <span>{retrying ? '重试中…' : '重试'}</span>
            </Button>
          ) : null}
        </div>
      ) : null}
      {chapters.length > 0 ? (
        <div>
          <button
            type="button"
            aria-expanded={historyOpen}
            onClick={() => setHistoryOpen((v) => !v)}
            className="v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1.5 rounded-chip border border-line bg-page px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <ChevronRight
              className={cn(
                'size-3.5 transition-transform duration-(--v2-dur-color)',
                historyOpen && 'rotate-90',
              )}
            />
            <span>执行过程（{steps.length} 步）</span>
          </button>
          {historyOpen ? (
            <div className="mt-2 flex flex-col gap-1.5">
              {chapters.map((ch) => (
                <ChapterRow key={ch.id} chapter={ch} defaultOpen={false} />
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
