/**
 * 管家主视图（ButlerPage，/butler）：
 * - 严守「一条线，三种行」原则，不加“全部 / 只看管家”过滤开关；
 * - 1 秒秒表严格下沉至运行项叶组件（消除整页每秒重绘），30 分钟可续窗口用精准单次 setTimeout 到期自动收起；
 * - 所有停止钮接入防双击锁，排队消息原地改词支持空值禁用、busy 锁、Enter/Esc 与 IME 守卫。
 */
import * as React from 'react';
import {
  Bot,
  Clock,
  Crosshair,
  Edit3,
  Loader2,
  Send,
  Square,
  Undo2,
} from 'lucide-react';
import { toast } from 'sonner';
import { useActiveRunIds, useStore } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import { useSharedSecondClock } from '../runtime/clock';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
} from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import { useImeGuard } from '../runtime/sharedHelpers';
import { useEntitiesByIds, useTopicTurns } from '../runtime/storeHooks';
import {
  FailedOpsRetryBar,
  FailoverBar,
  ModelConfigBar,
  NewTopicButton,
  SessionChip,
} from '../runtime/SharedBars';
import type { ButlerTrackInfo } from '../runtime/types';
import {
  useIsStopping,
  useWorkspace,
  useWorkspaceScope,
} from '../runtime/WorkspaceContext';

/** 叶级 1 秒运行项行组件：仅运行中条目订阅全局共享时钟，不联动重绘整张管家页。 */
const ButlerTrackRow = React.memo(function ButlerTrackRow({
  track,
  onJump,
  onStop,
}: {
  track: ButlerTrackInfo;
  onJump: (turnId: string) => void;
  onStop: (jobId: string, jobKey: string, label: string) => void;
}): React.ReactElement {
  const isRun = track.status === 'running';
  const nowSec = useSharedSecondClock(isRun);
  const stopKey = track.jobId || track.jobKey || 'butler';
  const stopping = useIsStopping(stopKey);
  const stageMeta = getLiveStageMeta(track.liveState.stage);
  const silence = computeLiveSilence(track.liveState, track.startedAt, nowSec);

  return (
    <div
      data-butler-track={track.track}
      data-butler-track-job={track.jobId || track.jobKey}
      className={cn(
        'flex flex-col gap-2 rounded-ctl border px-3 py-2.5 md:flex-row md:items-center md:justify-between',
        isRun && silence.isQuietWarn
          ? 'border-warn-line bg-warn-tint/40'
          : 'border-line bg-page',
      )}
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone={isRun ? (track.track >= 1 ? 'brand' : 'neutral') : 'neutral'}>
            {track.label}
          </Badge>
          {isRun ? (
            <Badge tone={silence.isQuietWarn ? 'warn' : stageMeta.tone}>
              <Loader2 className="v2-spin size-3" />
              <span>{stageMeta.shortLabel}</span>
            </Badge>
          ) : (
            <Badge tone="neutral">已停止</Badge>
          )}
          <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink">
            {track.summary}
          </span>
        </div>
        {isRun ? (
          <div className="v2-meta-row text-[11px] text-ink-3 tabular-nums">
            <span className="inline-flex items-center gap-1">
              <Clock className="size-3" />
              已跑 {formatDurationSeconds(silence.elapsedSec)}
            </span>
            <span>{stageMeta.label}</span>
          </div>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        <Button variant="quiet" size="sm" onClick={() => onJump(track.turnId)}>
          <Crosshair className="size-3.5" />
          <span>定位</span>
        </Button>
        {isRun ? (
          <Button
            variant="secondary"
            size="sm"
            disabled={stopping}
            data-stop-track-job={track.jobId || track.jobKey}
            onClick={() => onStop(track.jobId, track.jobKey, track.label)}
          >
            <Square className="size-3 fill-current" />
            <span>{stopping ? '正在停…' : '停止'}</span>
          </Button>
        ) : null}
      </div>
    </div>
  );
});

export function ButlerPage(): React.ReactElement {
  const store = useStore();
  const { engine, hubClient } = useWorkspace();
  const realButlerId = engine.getButlerTopicId();

  const cacheEpoch = useWorkspaceScope('cache:epoch');
  useWorkspaceScope('turns:butler');
  useWorkspaceScope(realButlerId ? `turns:${realButlerId}` : 'turns:butler_real_none');
  useWorkspaceScope('butler:tracks');
  useWorkspaceScope('butler:queued');
  const activeRunIds = useActiveRunIds();
  const activeRunEntities = useEntitiesByIds('turn', activeRunIds);
  void activeRunEntities;

  const butlerTurnsLiteral = useTopicTurns('butler');
  const butlerTurnsReal = useTopicTurns(realButlerId, Boolean(realButlerId));
  void butlerTurnsLiteral;
  void butlerTurnsReal;

  const chatIme = useImeGuard();
  const queueIme = useImeGuard();
  const [retryingJobId, setRetryingJobId] = React.useState<string | null>(null);

  React.useEffect(() => {
    void cacheEpoch;
    const loadId = realButlerId ?? (engine.isDemoOrMock() ? 'butler' : null);
    if (!loadId) return undefined;
    const ctrl = new AbortController();
    void engine.loadTopicTurns(loadId, ctrl.signal);
    return () => ctrl.abort();
  }, [cacheEpoch, engine, realButlerId]);

  const [windowTick, setWindowTick] = React.useState(0);
  const turns = engine.getTopicTurns(realButlerId ?? 'butler');
  const tracks = engine.getButlerTracks();
  const queued = engine.getButlerQueued();

  // 仅渲染运行中或仍在 30 分钟可续窗口内的事项
  const visibleTracks = React.useMemo(() => {
    void windowTick;
    const curSec = Math.floor(Date.now() / 1000);
    return tracks.filter(
      (t) =>
        t.status === 'running' ||
        (t.resumableUntil !== undefined && t.resumableUntil > curSec),
    );
  }, [tracks, windowTick]);

  // 仅按最早到期秒数驱动单次 setTimeout，避免输入打字等无关渲染反复销毁重建定时器
  const earliestExpirySec = React.useMemo(() => {
    let earliest: number | null = null;
    for (const t of visibleTracks) {
      if (t.status !== 'running' && t.resumableUntil !== undefined) {
        if (earliest === null || t.resumableUntil < earliest) {
          earliest = t.resumableUntil;
        }
      }
    }
    return earliest;
  }, [visibleTracks]);

  React.useEffect(() => {
    if (earliestExpirySec === null || typeof window === 'undefined') return undefined;
    const delayMs = Math.max(50, earliestExpirySec * 1000 - Date.now() + 50);
    const timer = window.setTimeout(() => {
      setWindowTick((n) => n + 1);
    }, Math.min(delayMs, 2_147_483_647));
    return () => window.clearTimeout(timer);
  }, [earliestExpirySec]);

  const runningTracks = visibleTracks.filter((t) => t.status === 'running');
  const parallelTracks = visibleTracks.filter((t) => t.track >= 1);
  const showParallelLens = parallelTracks.length >= 1;

  const [inputText, setInputText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const [editingQueueId, setEditingQueueId] = React.useState<string | null>(null);
  const [editingQueueText, setEditingQueueText] = React.useState('');
  const [queueBusyId, setQueueBusyId] = React.useState<string | null>(null);
  const [highlightedTurnId, setHighlightedTurnId] = React.useState<string | null>(null);
  const turnRefs = React.useRef<Record<string, HTMLElement | null>>({});
  const highlightTimerRef = React.useRef<number | null>(null);

  React.useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
        highlightTimerRef.current = null;
      }
    };
  }, []);

  const jumpToTurn = React.useCallback((turnId: string): void => {
    const el = turnRefs.current[turnId];
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setHighlightedTurnId(turnId);
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current);
      }
      highlightTimerRef.current = window.setTimeout(() => {
        highlightTimerRef.current = null;
        setHighlightedTurnId((cur) => (cur === turnId ? null : cur));
      }, 1500);
    }
  }, []);

  const handleStopTrack = React.useCallback(
    async (jobId: string, jobKey: string, label: string): Promise<void> => {
      try {
        await engine.stopRunByJobId('butler', jobId, jobKey);
        toast.success(`已单独停止「${label}」，其余在跑事项不受影响`);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '停止失败');
      }
    },
    [engine],
  );

  const handleOpenRuntime = React.useCallback((): void => {
    store.openRightRail('runtime', 'butler', { title: '运行监视' });
  }, [store]);

  const handleRetryTurn = React.useCallback(
    async (jobId: string): Promise<void> => {
      if (!jobId || retryingJobId) return;
      setRetryingJobId(jobId);
      try {
        await engine.recoverTurn('butler', jobId, 'retry');
        toast.success('已重新发起执行');
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '重试失败');
      } finally {
        setRetryingJobId(null);
      }
    },
    [engine, retryingJobId],
  );

  const handleSend = async (e?: React.FormEvent): Promise<void> => {
    e?.preventDefault();
    const clean = inputText.trim();
    if (!clean || sending) return;
    setSending(true);
    try {
      await engine.sendMessage('butler', clean);
      setInputText('');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleSaveQueueEdit = async (itemId: string): Promise<void> => {
    if (!editingQueueText.trim() || queueBusyId) return;
    setQueueBusyId(itemId);
    try {
      await engine.editButlerQueueItem(itemId, editingQueueText);
      setEditingQueueId(null);
      setEditingQueueText('');
      toast.success('已更新排队中的这句话');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '修改失败');
    } finally {
      setQueueBusyId(null);
    }
  };

  const handleWithdrawQueue = async (itemId: string): Promise<void> => {
    if (queueBusyId) return;
    setQueueBusyId(itemId);
    try {
      await engine.editButlerQueueItem(itemId, null);
      if (editingQueueId === itemId) {
        setEditingQueueId(null);
        setEditingQueueText('');
      }
      toast.success('已撤回排队消息');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '撤回失败');
    } finally {
      setQueueBusyId(null);
    }
  };

  return (
    <div data-butler-page="true" className="flex flex-col gap-4 pb-8">
      {/* 统一单行页头 */}
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-line bg-surface p-4 shadow-hairline">
        <div className="flex items-center gap-2.5">
          <span className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-brand-tint text-brand-ink">
            <Bot className="size-4" />
          </span>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="m-0 text-[18px] font-semibold text-ink">管家</h1>
              <Badge tone={runningTracks.length > 0 ? 'brand' : 'neutral'}>
                {runningTracks.length > 0 ? `还有 ${runningTracks.length} 件事在做` : '空闲'}
              </Badge>
            </div>
            <p className="mt-0.5 mb-0 text-[12px] text-ink-3">
              快速问答、拆分话题或转交专项负责人，所有过程实时可见、可逐项叫停。
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <NewTopicButton />
          <SessionChip scopeKey="butler" targetId="butler" />
        </div>
      </header>

      <FailedOpsRetryBar />
      <FailoverBar scopeKey="butler" />

      {/* 对话流（严守一条线、三种行：用户消息 / 派发卡 / 管家回复） */}
      <section aria-label="管家对话流" className="flex flex-col gap-3">
        {turns.length === 0 ? (
          <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
            还没有和管家的对话，在下方直接说你要办的事即可开始。
          </div>
        ) : (
          turns.map((turn) => {
            const isHighlighted = highlightedTurnId === turn.id;
            if (turn.role === 'dispatch') {
              return (
                <div
                  key={turn.id}
                  ref={(el) => {
                    turnRefs.current[turn.id] = el;
                  }}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3.5 py-2.5 text-[13px] text-ink-2"
                >
                  <div className="min-w-0 flex-1">
                    <TopicText text={turn.text} hubClient={hubClient} />
                  </div>
                  {turn.dispatchTargetNumber ? (
                    <TopicChip number={turn.dispatchTargetNumber} hubClient={hubClient} />
                  ) : null}
                </div>
              );
            }

            return (
              <article
                key={turn.id}
                ref={(el) => {
                  turnRefs.current[turn.id] = el;
                }}
                data-butler-turn={turn.id}
                className={cn(
                  'flex flex-col gap-2.5 rounded-card border p-4 transition-colors duration-(--v2-dur-color)',
                  turn.role === 'owner'
                    ? 'border-owner-line bg-owner-bg'
                    : 'border-line bg-surface shadow-hairline',
                  isHighlighted && 'ring-2 ring-brand',
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-ink-2">
                      {turn.role === 'owner' ? '你' : '管家'}
                    </span>
                    {turn.trackLabel ? (
                      <Badge tone={turn.track >= 1 ? 'brand' : 'neutral'}>{turn.trackLabel}</Badge>
                    ) : null}
                    {turn.replyQuote ? (
                      <span>
                        回你 {turn.replyQuote.timeLabel}
                        {turn.replyQuote.excerpt ? `「${turn.replyQuote.excerpt}」` : ''}
                      </span>
                    ) : null}
                  </div>
                </div>

                {turn.status === 'running' || turn.status === 'queued' ? (
                  <ProcessCard
                    turn={turn}
                    onStop={(jid, jkey) =>
                      void handleStopTrack(jid, jkey, turn.trackLabel || '当前对话')
                    }
                    onOpenRuntime={handleOpenRuntime}
                  />
                ) : null}

                {turn.text ? (
                  <div className="text-[14px] leading-relaxed text-ink">
                    <TopicText text={turn.text} hubClient={hubClient} />
                  </div>
                ) : null}

                {turn.status !== 'running' && turn.status !== 'queued' ? (
                  <ProcessCard
                    turn={turn}
                    retrying={retryingJobId === turn.jobId}
                    onRetry={(t) => void handleRetryTurn(t.jobId)}
                  />
                ) : null}
              </article>
            );
          })
        )}
      </section>

      {/* 同时在做的事透视条（仅存在并行运行中或 30 分钟可续项时展示） */}
      {showParallelLens ? (
        <section
          aria-label="同时在做的事"
          data-butler-parallel-lens="true"
          className="flex flex-col gap-2 rounded-card border border-brand-line bg-surface p-3.5 shadow-hairline"
        >
          <div className="flex items-center justify-between gap-2 text-[12px]">
            <span className="font-semibold text-ink">
              同时在做的事（{runningTracks.length} 项在做）
            </span>
            <span className="text-ink-3">每一项独立计时，点「停止」只停对应一项</span>
          </div>

          <div className="flex flex-col gap-2">
            {visibleTracks.map((tr) => (
              <ButlerTrackRow
                key={tr.jobKey}
                track={tr}
                onJump={jumpToTurn}
                onStop={handleStopTrack}
              />
            ))}
          </div>
        </section>
      ) : null}

      {/* 排队气泡：支持原地改词与撤回（含空值禁用、busy 锁、Enter/Esc 与 IME 守卫） */}
      {queued.length > 0 ? (
        <section aria-label="排队中的消息" className="flex flex-col gap-2">
          {queued.map((item) => {
            const isEditing = editingQueueId === item.id;
            const isBusy = queueBusyId === item.id;
            return (
              <div
                key={item.id}
                data-butler-queued={item.id}
                className="flex flex-col gap-2 rounded-ctl border border-dashed border-line-strong bg-page px-3.5 py-2.5 text-[13px]"
              >
                <div className="flex items-center justify-between gap-2">
                  <Badge tone="neutral">排队 #{item.order}</Badge>
                  {!isEditing ? (
                    <div className="flex items-center gap-1">
                      <Button
                        variant="quiet"
                        size="sm"
                        disabled={Boolean(queueBusyId)}
                        onClick={() => {
                          setEditingQueueId(item.id);
                          setEditingQueueText(item.text);
                        }}
                      >
                        <Edit3 className="size-3.5" />
                        <span>改词</span>
                      </Button>
                      <Button
                        variant="quiet"
                        size="sm"
                        disabled={Boolean(queueBusyId)}
                        onClick={() => void handleWithdrawQueue(item.id)}
                      >
                        <Undo2 className="size-3.5" />
                        <span>{isBusy ? '撤回中…' : '撤回'}</span>
                      </Button>
                    </div>
                  ) : null}
                </div>

                {isEditing ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={editingQueueText}
                      onChange={(e) => setEditingQueueText(e.target.value)}
                      onCompositionStart={queueIme.onCompositionStart}
                      onCompositionEnd={queueIme.onCompositionEnd}
                      onKeyDown={(e) => {
                        if (queueIme.isComposing(e)) return;
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          void handleSaveQueueEdit(item.id);
                        } else if (e.key === 'Escape') {
                          e.preventDefault();
                          setEditingQueueId(null);
                          setEditingQueueText('');
                        }
                      }}
                      className="v2-focus h-(--v2-ctl-md) min-w-[160px] flex-1 rounded-ctl border border-line bg-surface px-3 text-[13px] text-ink outline-none pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
                    />
                    <Button
                      variant="brand"
                      size="sm"
                      disabled={isBusy || !editingQueueText.trim()}
                      onClick={() => void handleSaveQueueEdit(item.id)}
                    >
                      {isBusy ? '保存中…' : '保存'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={isBusy}
                      onClick={() => {
                        setEditingQueueId(null);
                        setEditingQueueText('');
                      }}
                    >
                      取消
                    </Button>
                  </div>
                ) : (
                  <p className="m-0 text-ink-2">{item.text}</p>
                )}
              </div>
            );
          })}
        </section>
      ) : null}

      {/* 输入区 + 统一底部配置栏 */}
      <form
        onSubmit={(e) => void handleSend(e)}
        className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-3.5 shadow-hairline"
      >
        <div className="flex gap-2">
          <input
            type="text"
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            onCompositionStart={chatIme.onCompositionStart}
            onCompositionEnd={chatIme.onCompositionEnd}
            onKeyDown={(e) => {
              if (chatIme.guardFormEnter(e)) return;
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
            placeholder="对管家说一句话，简单问题直接答、复杂事自动开话题或进专项…"
            className="v2-focus h-(--v2-ctl-md) min-w-0 flex-1 rounded-ctl border border-line bg-field px-3 text-[14px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
          />
          <Button type="submit" variant="brand" size="md" disabled={sending || !inputText.trim()}>
            <Send className="size-3.5" />
            <span>发送</span>
          </Button>
        </div>
        <ModelConfigBar scopeKey="butler" />
      </form>
    </div>
  );
}
