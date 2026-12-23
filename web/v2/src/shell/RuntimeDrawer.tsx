/**
 * 桌面右栏与手机顶栏「运行」抽屉（RuntimeDrawer）：
 * - RuntimeTriggerButton 挂在 TopTabBar，轻量显示当前在跑与长命令总数；
 * - RuntimeDrawerHost 仅在 rightRail.slot === 'runtime' 时挂载内容体，关闭时零实体订阅；
 * - 桌面宽屏（>=1024px）作为可固定右侧栏展现，窄桌面走右侧 Drawer，手机端（<768px）走贴底抽屉。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Activity,
  ArrowRight,
  Clock,
  Loader2,
  Pin,
  Square,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { formatHubErrorMessage } from '@v2/net';
import type { CheckpointEntity, TopicEntity } from '@v2/shared';
import {
  useActiveRunIds,
  useRightRail,
  useStore,
  useTimerIds,
  useTimersSupported,
} from '@v2/store';
import { Badge, Button, cn, Drawer, DrawerContent, DrawerTitle } from '@v2/ui';
import { buildTopicPath } from '../routeTable';
import { useSharedSecondClock } from '../features/runtime/clock';
import { formatClockTime, formatDurationSeconds } from '../features/runtime/liveStages';
import { useEntitiesByIds } from '../features/runtime/storeHooks';
import { useIsStopping, useOptionalWorkspace } from '../features/runtime/WorkspaceContext';
import {
  buildRuntimeDrawerModel,
  isTimerRunningOrArmed,
  type RuntimeGroupMode,
  type RuntimeTimerRow,
  type RuntimeTurnRow,
} from './runtimeDrawerLogic';

function useViewportClass(): 'mobile' | 'tablet' | 'desktop' {
  const read = (): 'mobile' | 'tablet' | 'desktop' => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'desktop';
    if (window.matchMedia('(max-width: 767px)').matches) return 'mobile';
    if (window.matchMedia('(max-width: 1023px)').matches) return 'tablet';
    return 'desktop';
  };
  const [vp, setVp] = React.useState<'mobile' | 'tablet' | 'desktop'>(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mqMob = window.matchMedia('(max-width: 767px)');
    const mqTab = window.matchMedia('(max-width: 1023px)');
    const sync = (): void => setVp(read());
    sync();
    mqMob.addEventListener('change', sync);
    mqTab.addEventListener('change', sync);
    return () => {
      mqMob.removeEventListener('change', sync);
      mqTab.removeEventListener('change', sync);
    };
  }, []);
  return vp;
}

function restoreRuntimeTriggerFocus(): void {
  if (typeof document === 'undefined') return;
  const trigger = document.querySelector<HTMLButtonElement>('[data-runtime-trigger="true"]');
  if (trigger && typeof trigger.focus === 'function') {
    trigger.focus();
  }
}

/** 顶栏「运行」触发按钮（独立叶订阅，不影响 TopTabBar 其他部分重渲染）。 */
export const RuntimeTriggerButton = React.memo(function RuntimeTriggerButton(): React.ReactElement {
  const store = useStore();
  const activeRunIds = useActiveRunIds();
  const timerIds = useTimerIds();
  const timersSupported = useTimersSupported();
  const timers = useEntitiesByIds('timer', timerIds, timerIds.length > 0);
  const rightRail = useRightRail();

  const activeBgCount = React.useMemo(
    () => (timersSupported ? timers.filter((t) => t.kind === 'bg' && isTimerRunningOrArmed(t)).length : 0),
    [timers, timersSupported],
  );
  const totalCount = activeRunIds.length + activeBgCount;
  const open = rightRail.slot === 'runtime';

  const handleToggle = (): void => {
    if (open) {
      store.closeRightRail();
    } else {
      store.openRightRail('runtime', 'global', { title: '运行' });
    }
  };

  return (
    <button
      type="button"
      data-runtime-trigger="true"
      aria-expanded={open}
      aria-label={totalCount > 0 ? `运行抽屉（${totalCount} 项活跃）` : '运行抽屉'}
      title={timersSupported ? '查看在跑任务、后台长命令与回看记录' : '查看在跑与排队任务'}
      onClick={handleToggle}
      className={cn(
        'v2-focus v2-hit relative inline-flex size-11 shrink-0 cursor-pointer items-center justify-center gap-1.5 rounded-ctl border text-[12px] font-medium transition-colors md:h-7 md:w-auto md:px-2.5',
        open
          ? 'border-brand-line bg-brand-tint text-brand-ink'
          : 'border-transparent bg-transparent text-ink-2 hover:bg-hover hover:text-ink md:border-line md:bg-surface',
      )}
    >
      <Activity className="size-4 md:size-3.5" />
      <span className="hidden md:inline">运行</span>
      {totalCount > 0 ? (
        <span
          data-runtime-count={totalCount}
          className="inline-flex min-w-4 items-center justify-center rounded-full bg-brand px-1 font-mono text-[10.5px] leading-4 font-semibold text-brand-fg tabular-nums max-md:absolute max-md:top-1.5 max-md:right-1.5"
        >
          {totalCount}
        </span>
      ) : null}
    </button>
  );
});

const LiveTurnElapsed = React.memo(function LiveTurnElapsed({
  startedAt,
}: {
  startedAt: number;
}): React.ReactElement | null {
  const nowSec = useSharedSecondClock(startedAt > 0);
  if (startedAt <= 0) return null;
  const elapsed = Math.max(0, Math.floor(nowSec - startedAt));
  return (
    <span className="inline-flex items-center gap-1 font-mono text-[11px] text-ink-3 tabular-nums">
      <Clock className="size-3" />
      <span>{formatDurationSeconds(elapsed)}</span>
    </span>
  );
});

const RuntimeTurnCard = React.memo(function RuntimeTurnCard({
  row,
  showTopicTitle,
  onOpenTopic,
  onStopTurn,
  onWithdrawTurn,
}: {
  row: RuntimeTurnRow;
  showTopicTitle: boolean;
  onOpenTopic: (topicId: string) => void;
  onStopTurn: (topicId: string, jobId: string, jobKey: string, seenStatus: string) => Promise<void>;
  onWithdrawTurn: (topicId: string, jobId: string, seenStatus: string) => Promise<void>;
}): React.ReactElement {
  const stopping = useIsStopping(row.numericJobId || row.turn.job_key || row.topicId);
  const [busy, setBusy] = React.useState(false);

  return (
    <div
      data-runtime-turn={row.turn.job_key}
      className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page/60 px-3 py-2.5"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          {showTopicTitle ? (
            <button
              type="button"
              onClick={() => onOpenTopic(row.topicId)}
              className="v2-focus flex min-w-0 cursor-pointer items-center gap-1.5 border-0 bg-transparent p-0 text-left text-[12.5px] font-medium text-ink hover:text-brand-ink"
            >
              {row.topicNumber ? (
                <span className="shrink-0 font-mono text-[11px] font-semibold text-brand-ink tabular-nums">
                  T{row.topicNumber}
                </span>
              ) : null}
              <span className="min-w-0 truncate">{row.topicTitle}</span>
            </button>
          ) : null}

          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone={row.statusTone}>
              {row.category === 'running' ? <Loader2 className="v2-spin size-2.5" /> : <Clock className="size-2.5" />}
              <span>{row.statusLabel}</span>
            </Badge>
            {row.numericJobId ? (
              <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                #{row.numericJobId}
              </span>
            ) : null}
            {row.category === 'running' ? <LiveTurnElapsed startedAt={row.startedAt} /> : null}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {row.canStop ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={stopping || busy}
              data-runtime-stop-job={row.numericJobId}
              onClick={() => {
                setBusy(true);
                void onStopTurn(
                  row.topicId,
                  row.numericJobId,
                  row.turn.job_key,
                  row.turn.status,
                ).finally(() => setBusy(false));
              }}
            >
              <Square className="size-3 fill-current" />
              <span>{stopping || busy ? '正在停…' : '停止'}</span>
            </Button>
          ) : row.canWithdraw ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={busy}
              data-runtime-withdraw-job={row.numericJobId}
              onClick={() => {
                setBusy(true);
                void onWithdrawTurn(row.topicId, row.numericJobId, row.turn.status).finally(() =>
                  setBusy(false),
                );
              }}
            >
              <Trash2 className="size-3" />
              <span>{busy ? '撤回中…' : '撤回'}</span>
            </Button>
          ) : null}
        </div>
      </div>

      <p className="m-0 break-words text-[12px] leading-snug text-ink-2">{row.phaseText}</p>

      <div className="flex items-center justify-between gap-2 text-[11px] text-ink-3">
        <span>{row.modelLabel ?? '沿用默认模型'}</span>
        <button
          type="button"
          onClick={() => onOpenTopic(row.topicId)}
          className="v2-focus v2-hit inline-flex cursor-pointer items-center gap-0.5 border-0 bg-transparent p-0 text-[11.5px] font-medium text-brand-ink hover:underline"
        >
          <span>查看话题</span>
          <ArrowRight className="size-3" />
        </button>
      </div>
    </div>
  );
});

const RuntimeTimerCard = React.memo(function RuntimeTimerCard({
  row,
  showTopicTitle,
  onOpenTopic,
}: {
  row: RuntimeTimerRow;
  showTopicTitle: boolean;
  onOpenTopic: (topicId: string) => void;
}): React.ReactElement {
  const nextAtText = formatClockTime(row.nextAt);
  return (
    <div
      data-runtime-timer={row.timer.id}
      className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page/60 px-3 py-2.5"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 items-start gap-2">
          <span className="mt-0.5 inline-flex size-6 shrink-0 items-center justify-center rounded-[7px] border border-line bg-surface text-ink-2">
            {row.timerKind === 'bg' ? <Terminal className="size-3.5" /> : <Clock className="size-3.5" />}
          </span>
          <div className="flex min-w-0 flex-1 flex-col gap-0.5">
            <div className="break-words font-mono text-[12px] font-medium text-ink">
              {row.title}
            </div>
            <div className="v2-meta-row text-[11px] text-ink-3">
              <Badge tone={row.timerKind === 'bg' && row.isActive ? 'brand' : 'neutral'}>
                {row.kindLabel}
              </Badge>
              <span>{row.status}</span>
              {nextAtText ? <span className="font-mono tabular-nums">{nextAtText}</span> : null}
            </div>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-3">
        {row.timerKind === 'bg' ? (
          <span>直连暂不支持直接停长命令</span>
        ) : showTopicTitle && row.topicId ? (
          <span className="truncate">
            {row.topicNumber ? `T${row.topicNumber} ` : ''}
            {row.topicTitle}
          </span>
        ) : (
          <span />
        )}

        {row.topicId ? (
          <button
            type="button"
            onClick={() => onOpenTopic(row.topicId!)}
            className="v2-focus v2-hit inline-flex shrink-0 cursor-pointer items-center gap-0.5 border-0 bg-transparent p-0 text-[11.5px] font-medium text-brand-ink hover:underline"
          >
            <span>去话题处理</span>
            <ArrowRight className="size-3" />
          </button>
        ) : null}
      </div>
    </div>
  );
});

/** 仅在抽屉打开时挂载的内容体：承载真实在跑任务与后台长命令订阅。 */
function RuntimeDrawerBody({
  splitMode,
  showSplitToggle,
  onToggleSplit,
  onClose,
}: {
  splitMode: boolean;
  showSplitToggle: boolean;
  onToggleSplit: () => void;
  onClose: () => void;
}): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const workspace = useOptionalWorkspace();
  const activeRunIds = useActiveRunIds();
  const activeRuns = useEntitiesByIds('turn', activeRunIds);
  const timersSupported = useTimersSupported();
  const timerIds = useTimerIds();
  const timers = useEntitiesByIds('timer', timerIds, timersSupported && timerIds.length > 0);

  const [groupBy, setGroupBy] = React.useState<RuntimeGroupMode>('topic');

  const relatedTopicIds = React.useMemo(() => {
    const ids = new Set<string>();
    for (const run of activeRuns) if (run.topic_id) ids.add(run.topic_id);
    for (const tm of timers) if (tm.topic_id) ids.add(tm.topic_id);
    return Array.from(ids);
  }, [activeRuns, timers]);
  const relatedTopics = useEntitiesByIds('topic', relatedTopicIds);

  const runJobKeys = React.useMemo(
    () => Array.from(new Set(activeRuns.map((r) => r.job_key).filter(Boolean))),
    [activeRuns],
  );
  const checkpoints = useEntitiesByIds('checkpoint', runJobKeys);

  const model = React.useMemo(() => {
    const topicsById = new Map<string, TopicEntity>();
    for (const t of relatedTopics) topicsById.set(t.id, t);
    const checkpointsByJobKey = new Map<string, CheckpointEntity>();
    for (const cp of checkpoints) checkpointsByJobKey.set(cp.job_key, cp);
    return buildRuntimeDrawerModel({
      activeRuns,
      timers,
      topicsById,
      checkpointsByJobKey,
      groupBy,
    });
  }, [activeRuns, checkpoints, groupBy, relatedTopics, timers]);

  const handleOpenTopic = React.useCallback(
    (topicId: string) => {
      const topic = store.getEntity('topic', topicId);
      const path = buildTopicPath(topicId);
      store.openWorkTab({
        id: `topic:${topicId}`,
        path,
        title: topic?.title || (topic?.number ? `T${topic.number}` : '任务详情'),
        kind: 'topic',
        preview: true,
        topicNumber: topic?.number,
      });
      navigate(path);
      if (!splitMode) {
        onClose();
      }
    },
    [navigate, onClose, splitMode, store],
  );

  const handleStopTurn = React.useCallback(
    async (topicId: string, jobId: string, jobKey: string, seenStatus: string): Promise<void> => {
      if (!workspace) {
        toast.error('当前离线，暂无法发送停止');
        return;
      }
      try {
        await workspace.engine.stopRunByJobId(topicId, jobId, { jobKey, seenStatus });
        toast.success('停止请求已收下');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '发送停止失败'));
      }
    },
    [workspace],
  );

  const handleWithdrawTurn = React.useCallback(
    async (topicId: string, jobId: string, seenStatus: string): Promise<void> => {
      if (!workspace) {
        toast.error('当前离线，暂无法撤回排队');
        return;
      }
      try {
        await workspace.engine.withdrawQueuedTurn(topicId, jobId, { seenStatus });
        toast.success('撤回排队请求已收下');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '撤回排队失败'));
      }
    },
    [workspace],
  );

  return (
    <div data-runtime-drawer="true" className="flex h-full min-h-0 flex-col bg-surface text-ink">
      {/* 顶栏 */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
        <div className="flex items-center gap-2">
          <Activity className="size-4 text-brand-ink" />
          <span className="text-[14px] font-semibold text-ink">运行</span>
          {model.totalActiveCount > 0 ? (
            <Badge tone="brand">{model.totalActiveCount}</Badge>
          ) : null}
        </div>

        <div className="flex items-center gap-1">
          {showSplitToggle ? (
            <button
              type="button"
              aria-pressed={splitMode}
              title={splitMode ? '取消固定右栏（按 Esc 可收起）' : '固定右栏并排常看'}
              onClick={onToggleSplit}
              className={cn(
                'v2-focus v2-hit inline-flex size-7 cursor-pointer items-center justify-center rounded-ctl border-0 transition-colors',
                splitMode
                  ? 'bg-brand-tint text-brand-ink'
                  : 'bg-transparent text-ink-3 hover:bg-hover hover:text-ink',
              )}
            >
              <Pin className="size-3.5" />
            </button>
          ) : null}
          <button
            type="button"
            data-runtime-close="true"
            aria-label="关闭运行抽屉"
            onClick={onClose}
            className="v2-focus v2-hit inline-flex size-11 cursor-pointer items-center justify-center rounded-ctl border-0 bg-transparent text-ink-2 hover:bg-hover hover:text-ink md:size-7"
          >
            <X className="size-4" />
          </button>
        </div>
      </div>

      {/* 分组切换与计数条 */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-ink-3">
          <span>在做 {model.runningTurnCount}</span>
          {timersSupported ? (
            <>
              <span>·</span>
              <span>长命令 {model.bgCount}</span>
            </>
          ) : null}
          {model.queuedTurnCount > 0 ? (
            <>
              <span>·</span>
              <span>排队 {model.queuedTurnCount}</span>
            </>
          ) : null}
        </div>

        <div
          role="radiogroup"
          aria-label="分组方式"
          className="inline-flex rounded-full bg-inset p-0.5 text-[11.5px]"
        >
          <button
            type="button"
            role="radio"
            aria-checked={groupBy === 'topic'}
            data-runtime-group="topic"
            onClick={() => setGroupBy('topic')}
            className={cn(
              'v2-focus cursor-pointer rounded-full border-0 px-2.5 py-1 font-medium transition-colors max-md:min-h-9',
              groupBy === 'topic'
                ? 'bg-surface text-ink shadow-hairline'
                : 'bg-transparent text-ink-2 hover:text-ink',
            )}
          >
            按话题
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={groupBy === 'kind'}
            data-runtime-group="kind"
            onClick={() => setGroupBy('kind')}
            className={cn(
              'v2-focus cursor-pointer rounded-full border-0 px-2.5 py-1 font-medium transition-colors max-md:min-h-9',
              groupBy === 'kind'
                ? 'bg-surface text-ink shadow-hairline'
                : 'bg-transparent text-ink-2 hover:text-ink',
            )}
          >
            按类型
          </button>
        </div>
      </div>

      {/* 列表主体 */}
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-3.5 py-3">
        {!timersSupported ? (
          <div
            data-runtime-timers-unavailable="true"
            className="rounded-ctl border border-line bg-inset/50 px-3 py-2 text-[11.5px] leading-snug text-ink-3"
          >
            长命令暂未接入，请到旧页面看。
          </div>
        ) : null}
        {model.sections.length === 0 ? (
          <div
            data-runtime-empty="true"
            className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page/60 p-4 text-[12.5px] text-ink-3"
          >
            <div className="font-medium text-ink-2">
              {timersSupported ? '当前没有正在运行的任务或后台长命令' : '当前没有正在运行的任务'}
            </div>
            <p className="m-0 leading-relaxed">
              {timersSupported
                ? '当有话题在跑任务、挂起后台长命令（covey bg）或设有到点回来看时，会自动实时汇总在这里。'
                : '当有话题在跑任务或排队时，会自动实时汇总在这里。'}
            </p>
          </div>
        ) : (
          model.sections.map((section) => (
            <section key={section.id} className="flex flex-col gap-2">
              <div className="flex items-center justify-between gap-2 px-0.5 text-[11.5px] font-semibold text-ink-3">
                {section.topicId ? (
                  <button
                    type="button"
                    onClick={() => handleOpenTopic(section.topicId!)}
                    className="v2-focus flex min-w-0 cursor-pointer items-center gap-1.5 border-0 bg-transparent p-0 text-left font-semibold text-ink-2 hover:text-brand-ink"
                  >
                    {section.topicNumber ? (
                      <span className="shrink-0 font-mono text-brand-ink tabular-nums">
                        T{section.topicNumber}
                      </span>
                    ) : null}
                    <span className="truncate">{section.title}</span>
                  </button>
                ) : (
                  <span className="truncate">{section.title}</span>
                )}
                <span className="shrink-0 font-mono tabular-nums">{section.items.length}</span>
              </div>

              <div className="flex flex-col gap-2">
                {section.items.map((item) =>
                  item.kind === 'turn' ? (
                    <RuntimeTurnCard
                      key={item.id}
                      row={item}
                      showTopicTitle={groupBy === 'kind'}
                      onOpenTopic={handleOpenTopic}
                      onStopTurn={handleStopTurn}
                      onWithdrawTurn={handleWithdrawTurn}
                    />
                  ) : (
                    <RuntimeTimerCard
                      key={item.id}
                      row={item}
                      showTopicTitle={groupBy === 'kind'}
                      onOpenTopic={handleOpenTopic}
                    />
                  ),
                )}
              </div>
            </section>
          ))
        )}
      </div>

      {/* 底部诚实能力说明 */}
      <div className="shrink-0 border-t border-line px-3.5 py-2 text-[11px] leading-relaxed text-ink-3">
        {timersSupported
          ? '实时同步在跑任务、排队与后台长命令状态；长命令日志流与本地端口列表待后续直连接口开放。'
          : '实时同步在跑与排队任务；长命令暂未接入，请到旧页面看。'}
      </div>
    </div>
  );
}

/** 全局唯一右栏/抽屉宿主（挂载在 AppShell，关闭时零实体订阅）。 */
export const RuntimeDrawerHost = React.memo(function RuntimeDrawerHost(): React.ReactElement | null {
  const store = useStore();
  const rightRail = useRightRail();
  const viewport = useViewportClass();
  const isOpen = rightRail.slot === 'runtime';
  const effectiveDesktopRail = viewport === 'desktop';

  React.useEffect(() => {
    if (!isOpen) return undefined;
    const onKeyDown = (e: KeyboardEvent): void => {
      // 已被内层弹层（如输入框 @ / # / / 面板、外观浮层、命令面板）消费的 Esc 不再连带关闭右栏
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      const keepOpen = effectiveDesktopRail && rightRail.splitMode;
      store.closeRightRailOverlay(keepOpen);
      if (!keepOpen && effectiveDesktopRail) {
        restoreRuntimeTriggerFocus();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [effectiveDesktopRail, isOpen, rightRail.splitMode, store]);

  const handleCloseDesktopRail = React.useCallback((): void => {
    store.closeRightRail();
    restoreRuntimeTriggerFocus();
  }, [store]);

  if (!isOpen) return null;

  if (effectiveDesktopRail) {
    return (
      <aside
        aria-label="运行抽屉"
        data-runtime-rail="desktop"
        className="flex h-full w-[340px] shrink-0 flex-col border-l border-line bg-surface"
      >
        <RuntimeDrawerBody
          splitMode={rightRail.splitMode}
          showSplitToggle
          onToggleSplit={() => store.setRightRailSplitMode(!rightRail.splitMode)}
          onClose={handleCloseDesktopRail}
        />
      </aside>
    );
  }

  return (
    <Drawer
      side={viewport === 'mobile' ? 'bottom' : 'right'}
      open={isOpen}
      onOpenChange={(next) => {
        if (!next) store.closeRightRail();
      }}
    >
      <DrawerContent
        noPadding
        closable={false}
        className={viewport === 'mobile' ? 'h-[78dvh] rounded-t-[22px]' : undefined}
      >
        <DrawerTitle className="sr-only">运行抽屉</DrawerTitle>
        <RuntimeDrawerBody
          splitMode={false}
          showSplitToggle={false}
          onToggleSplit={() => undefined}
          onClose={() => store.closeRightRail()}
        />
      </DrawerContent>
    </Drawer>
  );
});
