/**
 * 无框 1px 竖线过程流卡片（ProcessCard）：
 * - 终态默认折叠为 1 行无框摘要（真实用时 + 步数/读写命令拆解 + 真实 diff 行数），展开后左缘 1px 细竖线串起全部步骤；
 * - 运行态直接展示无框顶行（状态徽标 + 阶段 + 1 秒叶级秒表）与 1px 竖线步骤流及检查点计划；
 * - 主运行轮已由聊天框承载停止钮时支持 hideStopButton 去重，彻底消除同屏双停止按钮；
 * - 超过 24 小时已清理的步骤诚实给出旧页面跳转提示。
 */
import * as React from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronRight,
  Clock,
  ExternalLink,
  FilePenLine,
  FileText,
  Flag,
  Globe,
  Loader2,
  MessageSquareText,
  Search,
  Sparkles,
  Square,
  Terminal,
  Wrench,
  XCircle,
} from 'lucide-react';
import type { CheckpointEntity, TurnEntity, TurnLiveState, TurnStepEntity } from '@v2/shared';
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
  classifyProcessStep,
  summarizeProcessStream,
  type ProcessStepVisualKind,
} from './processStreamLogic';
import {
  useIsStopping,
  useOptionalWorkspace,
  useOptionalWorkspaceScope,
} from './WorkspaceContext';

function StepKindIcon({
  kind,
  status,
}: {
  kind: ProcessStepVisualKind;
  status: 'running' | 'done' | 'failed';
}): React.ReactElement {
  if (status === 'running') {
    return <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" />;
  }
  if (status === 'failed') {
    return <XCircle className="size-3.5 shrink-0 text-err-ink" />;
  }
  switch (kind) {
    case 'note':
      return <MessageSquareText className="size-3.5 shrink-0 text-ink-3" />;
    case 'thought':
      return <Sparkles className="size-3.5 shrink-0 text-ink-3" />;
    case 'read':
      return <FileText className="size-3.5 shrink-0 text-ink-3" />;
    case 'search':
      return <Search className="size-3.5 shrink-0 text-ink-3" />;
    case 'web':
      return <Globe className="size-3.5 shrink-0 text-ink-3" />;
    case 'edit':
      return <FilePenLine className="size-3.5 shrink-0 text-ink-2" />;
    case 'command':
      return <Terminal className="size-3.5 shrink-0 text-ink-2" />;
    case 'stage':
      return <Flag className="size-3.5 shrink-0 text-brand-ink" />;
    default:
      return <Wrench className="size-3.5 shrink-0 text-ink-3" />;
  }
}

const ProcessStepLine = React.memo(function ProcessStepLine({
  step,
}: {
  step: TurnStepEntity;
}): React.ReactElement {
  const item = React.useMemo(() => classifyProcessStep(step), [step]);
  const [expanded, setExpanded] = React.useState(false);
  const hasExpandable = Boolean(item.detail);
  const isMonoPrimary =
    item.visualKind === 'command' ||
    item.visualKind === 'read' ||
    item.visualKind === 'edit' ||
    item.visualKind === 'search';
  const hasDiff = item.added !== null || item.removed !== null;
  const exitFailed = item.exitCode !== null && item.exitCode !== 0;

  const rowInner = (
    <>
      <StepKindIcon kind={item.visualKind} status={item.status} />
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[12.5px] leading-snug">
        {item.visualKind !== 'command' || !item.primary ? (
          <span
            className={cn(
              'shrink-0 font-medium',
              item.visualKind === 'stage' ? 'text-ink' : 'text-ink-2',
            )}
          >
            {item.verb}
          </span>
        ) : null}
        {item.primary && !(item.visualKind === 'command' && item.primary === item.verb) ? (
          <span
            className={cn(
              'min-w-0 break-words [overflow-wrap:anywhere]',
              isMonoPrimary ? 'font-mono text-[12px] text-ink' : 'text-ink-2',
            )}
          >
            {item.primary}
          </span>
        ) : null}
        {item.secondary ? (
          <span className="min-w-0 truncate font-mono text-[11.5px] text-ink-3">
            {item.secondary}
          </span>
        ) : null}
      </span>
      <span className="flex shrink-0 items-center gap-1.5 font-mono text-[11px] tabular-nums">
        {hasDiff ? (
          <span className="inline-flex items-center gap-1">
            {item.added !== null ? <span className="text-ok-ink">+{item.added}</span> : null}
            {item.removed !== null ? <span className="text-err-ink">−{item.removed}</span> : null}
          </span>
        ) : null}
        {item.exitCode !== null ? (
          <span
            className={cn(
              'rounded-chip px-1.5 py-0.5 text-[10.5px]',
              exitFailed ? 'bg-err-tint text-err-ink' : 'text-ink-3',
            )}
          >
            exit {item.exitCode}
          </span>
        ) : item.status === 'running' ? (
          <span className="text-brand-ink">在做</span>
        ) : item.status === 'failed' ? (
          <span className="text-err-ink">出错</span>
        ) : null}
        {hasExpandable ? (
          <ChevronRight
            className={cn(
              'size-3 text-ink-3 transition-transform duration-(--v2-dur-color)',
              expanded && 'rotate-90',
            )}
          />
        ) : null}
      </span>
    </>
  );

  return (
    <li className="flex flex-col gap-1">
      {hasExpandable ? (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="v2-focus flex min-h-6 w-full cursor-pointer items-center gap-2 rounded-chip border-0 bg-transparent px-1 py-0.5 text-left transition-colors hover:bg-hover/60 pointer-coarse:min-h-(--v2-hit)"
        >
          {rowInner}
        </button>
      ) : (
        <div className="flex min-h-6 items-center gap-2 px-1 py-0.5">{rowInner}</div>
      )}
      {expanded && item.detail ? (
        <pre className="m-0 ml-5 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-chip bg-inset/70 px-2.5 py-1.5 font-mono text-[11px] leading-relaxed text-ink-2">
          {item.detail}
        </pre>
      ) : null}
    </li>
  );
});

const ChapterStreamSection = React.memo(function ChapterStreamSection({
  chapter,
  showHeading,
  defaultOpen,
}: {
  chapter: ProcessChapter;
  showHeading: boolean;
  defaultOpen: boolean;
}): React.ReactElement {
  const [open, setOpen] = React.useState(defaultOpen);
  const visibleSteps = showHeading
    ? chapter.steps.filter((s, idx) => !(idx === 0 && s.kind === 'stage'))
    : chapter.steps;

  if (!showHeading) {
    return (
      <ul className="m-0 flex list-none flex-col gap-0.5 p-0">
        {visibleSteps.map((step) => (
          <ProcessStepLine key={step.step_seq} step={step} />
        ))}
      </ul>
    );
  }

  return (
    <div className="flex flex-col gap-0.5">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="v2-focus flex min-h-7 w-full cursor-pointer items-center gap-1.5 rounded-chip border-0 bg-transparent px-1 py-0.5 text-left text-[12px] font-medium text-ink transition-colors hover:bg-hover/60 pointer-coarse:min-h-(--v2-hit)"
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
      {open && visibleSteps.length > 0 ? (
        <ul className="m-0 ml-2.5 flex list-none flex-col gap-0.5 border-l border-(--v2-rail-line) pl-3">
          {visibleSteps.map((step) => (
            <ProcessStepLine key={step.step_seq} step={step} />
          ))}
        </ul>
      ) : null}
    </div>
  );
});

function CheckpointPlanInline({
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
      className="flex flex-col gap-1.5 py-0.5 text-[12px]"
    >
      {checkpoint.next_step ? (
        <div className="min-w-0 break-words text-ink-2">
          <span className="font-medium text-ink">下一步：</span>
          <span>{checkpoint.next_step}</span>
        </div>
      ) : null}
      {plan.length > 0 ? (
        <div className="flex flex-col gap-1">
          <div className="text-[11px] font-medium text-ink-3 tabular-nums">
            步骤计划（{doneCount}/{plan.length}）
          </div>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {plan.map((step, idx) => (
              <li key={`${idx}-${step.title}`} className="flex items-center gap-2">
                {step.status === 'done' ? (
                  <Check className="size-3.5 shrink-0 text-ok-ink" />
                ) : step.status === 'doing' ? (
                  <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" />
                ) : (
                  <span className="inline-flex size-3.5 shrink-0 items-center justify-center font-mono text-[10px] text-ink-3">
                    {idx + 1}
                  </span>
                )}
                <span
                  className={cn(
                    'min-w-0 break-words',
                    step.status === 'done' ? 'text-ink-3' : 'text-ink',
                  )}
                >
                  {step.title}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/** 独立叶级 1 秒秒表与可选停钮：仅在任务运行中订阅时钟，避免外层列表每秒重绘。 */
function RunningHeader({
  turn,
  checkpoint,
  effectiveLive,
  onStop,
  hideStopButton,
}: {
  turn: TurnEntity;
  checkpoint?: CheckpointEntity;
  effectiveLive: (TurnLiveState & { last_activity_at?: number }) | null;
  onStop?: (jobId: string, jobKey: string) => void;
  hideStopButton?: boolean;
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

        <div className="flex shrink-0 items-center gap-2">
          <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-3 tabular-nums">
            <Clock className="size-3.5" />
            <span>已跑 {formatDurationSeconds(silence.elapsedSec)}</span>
          </span>
          {onStop && !hideStopButton && turn.status !== 'cancel_requested' ? (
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
  hideStopButton?: boolean;
  onLoadSteps?: (jobKey: string) => Promise<number>;
  stepsLoaded?: boolean;
  oldPageUrl?: string | null;
}

export function ProcessCard({
  turn,
  onStop,
  hideStopButton = false,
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
  const summary = React.useMemo(
    () => summarizeProcessStream(turn, storeSteps),
    [storeSteps, turn],
  );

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

  React.useEffect(() => {
    if (stepsEpochVer === lastRefreshedEpochRef.current) return undefined;
    lastRefreshedEpochRef.current = stepsEpochVer;
    if (!onLoadSteps || effectiveStepsLoaded) return undefined;
    if (!isRunning && !historyOpen) return undefined;
    void runLoadSteps(onLoadSteps);
    return undefined;
  }, [effectiveStepsLoaded, historyOpen, isRunning, onLoadSteps, runLoadSteps, stepsEpochVer]);

  const showChapterHeadings =
    chapters.length > 1 || (chapters.length === 1 && chapters[0].steps[0]?.kind === 'stage');

  // ── 1) 运行态：无框顶行 + 1px 细竖线串起计划与实时步骤流 ─────────────────────
  if (isRunning) {
    const hasRailBody =
      Boolean(checkpoint && ((checkpoint.plan?.length ?? 0) > 0 || checkpoint.next_step)) ||
      chapters.length > 0;
    return (
      <div
        data-process-card="running"
        data-job-key={turn.job_key}
        className="flex flex-col gap-2 py-0.5"
      >
        <RunningHeader
          turn={turn}
          checkpoint={checkpoint}
          effectiveLive={effectiveLive}
          onStop={onStop}
          hideStopButton={hideStopButton}
        />

        {hasRailBody ? (
          <div
            data-process-rail={turn.job_key}
            className="ml-2 flex flex-col gap-2 border-l border-(--v2-rail-line) pl-3.5"
          >
            {checkpoint ? <CheckpointPlanInline checkpoint={checkpoint} /> : null}

            {chapters.length > 0 ? (
              <div className="flex flex-col gap-1">
                {earlier.length > 0 ? (
                  <button
                    type="button"
                    onClick={() => setShowEarlier((v) => !v)}
                    className="v2-focus self-start rounded-chip border-0 bg-transparent px-1.5 py-0.5 text-[12px] font-medium text-ink-3 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
                  >
                    {showEarlier ? '收起更早章节' : `展开更早 ${earlier.length} 章`}
                  </button>
                ) : null}
                {showEarlier
                  ? earlier.map((ch) => (
                      <ChapterStreamSection
                        key={ch.id}
                        chapter={ch}
                        showHeading={showChapterHeadings}
                        defaultOpen={false}
                      />
                    ))
                  : null}
                {recent.map((ch) => (
                  <ChapterStreamSection
                    key={ch.id}
                    chapter={ch}
                    showHeading={showChapterHeadings}
                    defaultOpen
                  />
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  // ── 2) 终态：1 行无框摘要 + 按需展开 1px 细竖线过程流 ───────────────────────
  const reportedCount = summary.totalSteps;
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

  const summarySegments = [
    summary.durationText,
    summary.breakdownParts.length > 0 ? summary.breakdownParts.join(' · ') : null,
  ].filter(Boolean);

  return (
    <div className="flex flex-col gap-1.5">
      {reportedCount > 0 ? (
        <div>
          <button
            type="button"
            aria-expanded={historyOpen}
            data-steps-toggle={turn.job_key}
            onClick={() => void handleToggleHistory()}
            className="v2-focus v2-hit flex min-h-7 w-full cursor-pointer items-center justify-between gap-2 rounded-ctl border-0 bg-transparent px-1.5 py-1 text-left text-[12px] text-ink-3 transition-colors hover:bg-hover/70 hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <span className="flex min-w-0 flex-1 items-center gap-1.5">
              {summary.hasFailed ? (
                <XCircle className="size-3.5 shrink-0 text-err-ink" />
              ) : (
                <CheckCircle2 className="size-3.5 shrink-0 text-ok-ink" />
              )}
              <span className="min-w-0 truncate font-medium text-ink-2">
                {summarySegments.length > 0
                  ? summarySegments.join(' · ')
                  : `执行过程（${reportedCount} 步）`}
              </span>
            </span>

            <span className="flex shrink-0 items-center gap-1.5 font-mono text-[11px] tabular-nums">
              {summary.totalAdded !== null || summary.totalRemoved !== null ? (
                <span className="inline-flex items-center gap-1">
                  {summary.totalAdded !== null ? (
                    <span className="text-ok-ink">+{summary.totalAdded}</span>
                  ) : null}
                  {summary.totalRemoved !== null ? (
                    <span className="text-err-ink">−{summary.totalRemoved}</span>
                  ) : null}
                </span>
              ) : null}
              <ChevronRight
                className={cn(
                  'size-3.5 text-ink-3 transition-transform duration-(--v2-dur-color)',
                  historyOpen && 'rotate-90',
                )}
              />
            </span>
          </button>

          {historyOpen ? (
            <div
              data-process-rail={turn.job_key}
              className="mt-1 ml-2.5 flex flex-col gap-1.5 border-l border-(--v2-rail-line) pl-3.5 py-0.5"
            >
              {loadingSteps && chapters.length === 0 ? (
                <div className="flex items-center gap-2 py-1 text-[12px] text-ink-3">
                  <Loader2 className="v2-spin size-3.5" />
                  <span>正在加载执行步骤…</span>
                </div>
              ) : chapters.length > 0 ? (
                <>
                  {loadingSteps ? (
                    <div className="flex items-center gap-1.5 text-[11px] text-ink-3">
                      <Loader2 className="v2-spin size-3" />
                      <span>正在刷新执行步骤…</span>
                    </div>
                  ) : null}
                  {chapters.map((ch) => (
                    <ChapterStreamSection
                      key={ch.id}
                      chapter={ch}
                      showHeading={showChapterHeadings}
                      defaultOpen={chapters.length === 1}
                    />
                  ))}
                </>
              ) : purgedHint ? (
                <div className="flex flex-wrap items-center gap-2 py-1 text-[12px] text-ink-3">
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
