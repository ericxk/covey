/**
 * 任务执行过程与检查点卡片（ProcessCard）：
 * - 在跑态展示状态标签（在做 / 已跑完，正在送 / 正在停）、checkpoint.phase / next_step / plan 与步骤章节；
 * - live_state 为空时不触发 3 分钟假静默告警；拿不到正整数 target_job_id 时禁用停止按钮；
 * - 终态按需展开执行步骤（after_seq=0 重拉），超过 24 小时已清理时给出旧页面链接提示。
 */
import * as React from 'react';
import {
  AlertTriangle,
  Check,
  ChevronRight,
  Clock,
  ExternalLink,
  Loader2,
  Square,
  Wrench,
  XCircle,
} from 'lucide-react';
import type { CheckpointEntity, TurnEntity, TurnLiveState } from '@v2/shared';
import { useCheckpoint, useTurnLive, useTurnSteps } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { useSharedSecondClock } from './clock';
import {
  computeLiveSilence,
  formatDurationSeconds,
  groupStepsIntoChapters,
  splitRecentChapters,
  type ProcessChapter,
} from './liveStages';
import {
  describeTurnStatus,
  extractNumericJobIdFromTurn,
  isTurnStepsLikelyPurged,
} from './onlineDetail';
import { shouldFetchStepsOnExpand } from './mockWorkspace';
import {
  useIsStopping,
  useOptionalWorkspace,
  useOptionalWorkspaceScope,
} from './WorkspaceContext';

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
            const payload = step.payload && typeof step.payload === 'object' ? step.payload : {};
            const label =
              typeof payload.title === 'string' && payload.title
                ? payload.title
                : typeof payload.name === 'string' && payload.name
                  ? payload.name
                  : `步骤 #${step.step_seq}`;
            const detail =
              typeof payload.detail === 'string' && payload.detail.trim()
                ? payload.detail.trim()
                : '';
            return (
              <li key={step.step_seq} className="flex items-start gap-2">
                <Wrench className="mt-0.5 size-3 shrink-0 text-ink-3" />
                <div className="min-w-0 flex-1">
                  <div className="break-words text-ink">{label}</div>
                  {detail ? (
                    <div className="mt-0.5 break-all font-mono text-[11px] text-ink-3">{detail}</div>
                  ) : null}
                </div>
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

function CheckpointPlanBlock({
  checkpoint,
}: {
  checkpoint: CheckpointEntity;
}): React.ReactElement | null {
  const plan = checkpoint.plan ?? [];
  if (plan.length === 0 && !checkpoint.next_step) return null;
  const doneCount = plan.filter((s) => s.status === 'done').length;

  return (
    <div
      data-checkpoint-plan={checkpoint.job_key}
      className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page/80 px-3 py-2 text-[12px]"
    >
      {checkpoint.next_step ? (
        <div className="text-ink-2">
          <span className="font-medium text-ink">下一步：</span>
          <span>{checkpoint.next_step}</span>
        </div>
      ) : null}
      {plan.length > 0 ? (
        <div className="flex flex-col gap-1">
          <div className="text-[11px] font-medium text-ink-3">
            步骤计划（{doneCount}/{plan.length}）
          </div>
          <div className="grid grid-cols-1 gap-1 sm:grid-cols-2">
            {plan.map((step, idx) => (
              <div
                key={`${idx}-${step.title}`}
                className="flex items-center gap-1.5 rounded-chip border border-line bg-surface px-2 py-1"
              >
                {step.status === 'done' ? (
                  <Check className="size-3 shrink-0 text-ok-ink" />
                ) : step.status === 'doing' ? (
                  <Loader2 className="v2-spin size-3 shrink-0 text-brand-ink" />
                ) : (
                  <span className="inline-flex size-3 shrink-0 items-center justify-center font-mono text-[10px] text-ink-3">
                    {idx + 1}
                  </span>
                )}
                <span className={cn('min-w-0 truncate', step.status === 'done' ? 'text-ink-3' : 'text-ink')}>
                  {step.title}
                </span>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** 独立叶级 1 秒秒表与停钮：仅在任务运行中订阅时钟，避免外层列表每秒重绘。 */
function RunningHeader({
  turn,
  checkpoint,
  effectiveLive,
  onStop,
}: {
  turn: TurnEntity;
  checkpoint?: CheckpointEntity;
  effectiveLive: (TurnLiveState & { last_activity_at?: number }) | null;
  onStop?: (jobId: string, jobKey: string) => void;
}): React.ReactElement {
  const nowSec = useSharedSecondClock(true);
  const statusInfo = describeTurnStatus(turn);
  const numericJobId = extractNumericJobIdFromTurn(turn);
  const stopping = useIsStopping(numericJobId || turn.job_key || turn.topic_id);
  const startBase = turn.started_at || turn.created_at || nowSec;
  const silence = computeLiveSilence(effectiveLive, startBase, nowSec);

  const phaseText =
    effectiveLive?.label ||
    checkpoint?.phase ||
    turn.status_message ||
    (statusInfo.isFinishingDelivery ? '模型已跑完，正在送出回复' : '正在推进本轮任务');

  const stopDisabled = stopping || !statusInfo.canStop || !numericJobId;

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <Badge tone={silence.isQuietWarn ? 'warn' : statusInfo.tone}>
            <Loader2 className="v2-spin size-3" />
            <span>{statusInfo.label}</span>
          </Badge>
          <span className="min-w-0 break-words text-[13px] font-medium text-ink">{phaseText}</span>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-3 tabular-nums">
            <Clock className="size-3.5" />
            <span>已跑 {formatDurationSeconds(silence.elapsedSec)}</span>
          </span>
          {onStop && turn.status !== 'cancel_requested' ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={stopDisabled}
              data-stop-job={numericJobId || ''}
              title={!numericJobId ? '等待服务端分配任务号，暂不能发送停止' : '停止当前在跑任务'}
              onClick={() => {
                if (numericJobId) onStop(numericJobId, turn.job_key);
              }}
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
  turn: TurnEntity;
  onStop?: (jobId: string, jobKey: string) => void;
  onLoadSteps?: (jobKey: string) => Promise<number>;
  stepsLoaded?: boolean;
  oldPageUrl?: string | null;
}

export function ProcessCard({
  turn,
  onStop,
  onLoadSteps,
  stepsLoaded = false,
  oldPageUrl,
}: ProcessCardProps): React.ReactElement | null {
  const storeLive = useTurnLive(turn.job_key);
  const storeSteps = useTurnSteps(turn.job_key);
  const storeCheckpoint = useCheckpoint(turn.job_key);
  const checkpoint = storeCheckpoint ?? turn.checkpoint ?? undefined;

  const isRunning = turn.status === 'running' || turn.status === 'cancel_requested';
  const effectiveLive = storeLive?.live_state ?? turn.live_state ?? null;
  const chapters = React.useMemo(() => groupStepsIntoChapters(storeSteps), [storeSteps]);
  const { earlier, recent } = React.useMemo(() => splitRecentChapters(chapters), [chapters]);

  const workspace = useOptionalWorkspace();
  const stepsEpochVer = useOptionalWorkspaceScope('steps:epoch');
  const jobStepsVer = useOptionalWorkspaceScope(`steps:${turn.job_key}`);
  void jobStepsVer;
  const effectiveStepsLoaded = workspace
    ? workspace.engine.hasLoadedTurnSteps(turn.job_key)
    : stepsLoaded;

  const [showEarlier, setShowEarlier] = React.useState(false);
  const [historyOpen, setHistoryOpen] = React.useState(false);
  const [loadingSteps, setLoadingSteps] = React.useState(false);
  const lastRefreshedEpochRef = React.useRef(stepsEpochVer);
  const lastJobKeyRef = React.useRef(turn.job_key);

  if (lastJobKeyRef.current !== turn.job_key) {
    lastJobKeyRef.current = turn.job_key;
    lastRefreshedEpochRef.current = stepsEpochVer;
  }

  const loadTokenRef = React.useRef(0);
  React.useEffect(() => {
    setLoadingSteps(false);
    return () => {
      loadTokenRef.current += 1;
    };
  }, [turn.job_key]);

  // 手动展开与重连刷新共用加载入口，仅最后一次发起的加载负责收起提示（不跟随重连 effect 清理）。
  const runLoadSteps = React.useCallback(
    async (load: (jobKey: string) => Promise<number>): Promise<void> => {
      const token = ++loadTokenRef.current;
      setLoadingSteps(true);
      try {
        await load(turn.job_key);
      } finally {
        if (loadTokenRef.current === token) {
          setLoadingSteps(false);
        }
      }
    },
    [turn.job_key],
  );

  // WS 普通重连使步骤缓存失效后，仅对当前已展开的历史任务或在跑任务按需从 after_seq=0 重拉。
  React.useEffect(() => {
    if (stepsEpochVer === lastRefreshedEpochRef.current) return undefined;
    lastRefreshedEpochRef.current = stepsEpochVer;
    if (!onLoadSteps || effectiveStepsLoaded) return undefined;
    if (!isRunning && !historyOpen) return undefined;
    void runLoadSteps(onLoadSteps);
    return undefined;
  }, [effectiveStepsLoaded, historyOpen, isRunning, onLoadSteps, runLoadSteps, stepsEpochVer]);

  if (isRunning) {
    return (
      <div
        data-process-card="running"
        data-job-key={turn.job_key}
        className="flex flex-col gap-2.5 rounded-ctl border border-line-strong bg-page/40 p-3"
      >
        <RunningHeader
          turn={turn}
          checkpoint={checkpoint}
          effectiveLive={effectiveLive}
          onStop={onStop}
        />

        {checkpoint ? <CheckpointPlanBlock checkpoint={checkpoint} /> : null}

        {chapters.length > 0 ? (
          <div className="flex flex-col gap-1.5">
            {earlier.length > 0 ? (
              <button
                type="button"
                onClick={() => setShowEarlier((v) => !v)}
                className="v2-focus self-start rounded-chip border border-line bg-surface px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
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

  const reportedCount = Math.max(storeSteps.length, turn.tool_step_count ?? 0);
  if (reportedCount === 0 && !checkpoint?.plan?.length) return null;

  const handleToggleHistory = async (): Promise<void> => {
    const nextOpen = !historyOpen;
    setHistoryOpen(nextOpen);
    if (
      nextOpen &&
      shouldFetchStepsOnExpand({
        stepsLoaded: effectiveStepsLoaded,
        cachedStepCount: storeSteps.length,
      }) &&
      onLoadSteps &&
      !loadingSteps
    ) {
      await runLoadSteps(onLoadSteps);
    }
  };

  const purgedHint =
    historyOpen &&
    !loadingSteps &&
    storeSteps.length === 0 &&
    (effectiveStepsLoaded || isTurnStepsLikelyPurged(turn));

  return (
    <div className="flex flex-col gap-2">
      {reportedCount > 0 ? (
        <div>
          <button
            type="button"
            aria-expanded={historyOpen}
            data-steps-toggle={turn.job_key}
            onClick={() => void handleToggleHistory()}
            className="v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1.5 rounded-chip border border-line bg-page px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <ChevronRight
              className={cn(
                'size-3.5 transition-transform duration-(--v2-dur-color)',
                historyOpen && 'rotate-90',
              )}
            />
            <span>执行过程（{reportedCount} 步）</span>
          </button>

          {historyOpen ? (
            <div className="mt-2 flex flex-col gap-1.5">
              {loadingSteps && chapters.length === 0 ? (
                <div className="flex items-center gap-2 px-1 py-1 text-[12px] text-ink-3">
                  <Loader2 className="v2-spin size-3.5" />
                  <span>正在加载执行步骤…</span>
                </div>
              ) : chapters.length > 0 ? (
                <>
                  {loadingSteps ? (
                    <div className="flex items-center gap-1.5 px-1 text-[11px] text-ink-3">
                      <Loader2 className="v2-spin size-3" />
                      <span>正在刷新执行步骤…</span>
                    </div>
                  ) : null}
                  {chapters.map((ch) => (
                    <ChapterRow key={ch.id} chapter={ch} defaultOpen={false} />
                  ))}
                </>
              ) : purgedHint ? (
                <div className="flex flex-wrap items-center gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-3">
                  <span>超过 24 小时的执行步骤已清理，完整记录可在旧页面查看。</span>
                  {oldPageUrl ? (
                    <a
                      href={oldPageUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-brand-ink no-underline hover:underline"
                    >
                      <span>打开旧页面</span>
                      <ExternalLink className="size-3" />
                    </a>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
