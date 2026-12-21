/**
 * 管家主视图（ButlerPage，/butler）：
 * - 严守「一条线，三种行」原则，不加“全部 / 只看管家”过滤开关；
 * - 并行支线 1..N 透视条：展示主线 + 各并行支线的独立 7 态阶段与 1 秒秒表，
 *   支持一键定位对应轮次与按 target_job_id 单路精准停止（绝不误停其他轨）；
 * - 底部排队气泡支持原地改词与撤回；统一 FailoverBar、ProcessCard 与底部配置栏。
 */
import * as React from 'react';
import {
  Activity,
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
import { useStore } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
} from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import {
  FailoverBar,
  ModelConfigBar,
  NewTopicButton,
  SessionChip,
} from '../runtime/SharedBars';
import { useWorkspace, useWorkspaceVersion } from '../runtime/WorkspaceContext';

function useButlerSecondClock(active: boolean): number {
  const [nowSec, setNowSec] = React.useState(() => Math.floor(Date.now() / 1000));
  React.useEffect(() => {
    if (!active) return undefined;
    const id = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return nowSec;
}

export function ButlerPage(): React.ReactElement {
  useWorkspaceVersion();
  const store = useStore();
  const { engine, hubClient } = useWorkspace();

  const turns = engine.getTopicTurns('butler');
  const tracks = engine.getButlerTracks();
  const queued = engine.getButlerQueued();

  const runningTracks = tracks.filter((t) => t.status === 'running');
  const nowSec = useButlerSecondClock(runningTracks.length > 0);
  const parallelTracks = tracks.filter(
    (t) =>
      t.track >= 1 &&
      (t.status === 'running' ||
        t.status === 'resumable' ||
        (t.resumableUntil !== undefined && t.resumableUntil > nowSec)),
  );
  const showParallelLens = parallelTracks.length >= 1;

  const [inputText, setInputText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const [editingQueueId, setEditingQueueId] = React.useState<string | null>(null);
  const [editingQueueText, setEditingQueueText] = React.useState('');
  const [highlightedTurnId, setHighlightedTurnId] = React.useState<string | null>(null);
  const composingRef = React.useRef(false);
  const turnRefs = React.useRef<Record<string, HTMLElement | null>>({});

  const jumpToTurn = (turnId: string): void => {
    const el = turnRefs.current[turnId];
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setHighlightedTurnId(turnId);
      window.setTimeout(() => {
        setHighlightedTurnId((cur) => (cur === turnId ? null : cur));
      }, 1500);
    }
  };

  const handleStopTrack = async (jobId: string, jobKey: string, label: string): Promise<void> => {
    try {
      await engine.stopRunByJobId('butler', jobId, jobKey);
      toast.success(`已单独停止「${label}」，其余在跑事项不受影响`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '停止失败');
    }
  };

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
    if (!editingQueueText.trim()) return;
    try {
      await engine.editButlerQueueItem(itemId, editingQueueText);
      setEditingQueueId(null);
      setEditingQueueText('');
      toast.success('已更新排队中的这句话');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '修改失败');
    }
  };

  const handleWithdrawQueue = async (itemId: string): Promise<void> => {
    try {
      await engine.editButlerQueueItem(itemId, null);
      toast.success('已撤回排队消息');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '撤回失败');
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
                {runningTracks.length > 0
                  ? `还有 ${runningTracks.length} 件事在做`
                  : '空闲'}
              </Badge>
            </div>
            <p className="mt-0.5 mb-0 text-[12px] text-ink-3">
              快速问答、拆分话题或转交专项负责人，所有过程实时可见、可单路叫停。
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <NewTopicButton />
          <SessionChip scopeKey="butler" targetId="butler" />
          <Button
            variant="quiet"
            size="sm"
            onClick={() => store.openRightRail('runtime', 'butler', { title: '运行监视' })}
          >
            <Activity className="size-3.5" />
            <span>运行监视</span>
          </Button>
        </div>
      </header>

      <FailoverBar scopeKey="butler" />

      {/* 对话流（严守一条线、三种行：用户消息 / 派发卡 / 管家回复） */}
      <section aria-label="管家对话流" className="flex flex-col gap-3">
        {turns.map((turn) => {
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
                    void handleStopTrack(jid, jkey, turn.trackLabel || '主线')
                  }
                  onOpenRuntime={() =>
                    store.openRightRail('runtime', 'butler', { title: '运行监视' })
                  }
                />
              ) : null}

              {turn.text ? (
                <div className="text-[14px] leading-relaxed text-ink">
                  <TopicText text={turn.text} hubClient={hubClient} />
                </div>
              ) : null}

              {turn.status !== 'running' && turn.status !== 'queued' ? (
                <ProcessCard turn={turn} />
              ) : null}
            </article>
          );
        })}
      </section>

      {/* 并行支线 1..N 透视条（仅存在运行中或 30 分钟可续支线时出现） */}
      {showParallelLens ? (
        <section
          aria-label="同时在做的事"
          data-butler-parallel-lens="true"
          className="flex flex-col gap-2 rounded-card border border-brand-line bg-surface p-3.5 shadow-hairline"
        >
          <div className="flex items-center justify-between gap-2 text-[12px]">
            <span className="font-semibold text-ink">
              同时在做的事（{tracks.filter((t) => t.status === 'running').length} 项在做）
            </span>
            <span className="text-ink-3">每一项独立计时，点「停止」只停对应一项</span>
          </div>

          <div className="flex flex-col gap-2">
            {tracks.map((tr) => {
              const stageMeta = getLiveStageMeta(tr.liveState.stage);
              const silence = computeLiveSilence(tr.liveState, tr.startedAt, nowSec);
              const isRun = tr.status === 'running';
              return (
                <div
                  key={tr.jobId}
                  data-butler-track={tr.track}
                  data-butler-track-job={tr.jobId}
                  className={cn(
                    'flex flex-col gap-2 rounded-ctl border px-3 py-2.5 md:flex-row md:items-center md:justify-between',
                    isRun && silence.isQuietWarn
                      ? 'border-warn-line bg-warn-tint/40'
                      : 'border-line bg-page',
                  )}
                >
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={isRun ? (tr.track >= 1 ? 'brand' : 'neutral') : 'neutral'}>
                        {tr.label}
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
                        {tr.summary}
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
                    <Button variant="quiet" size="sm" onClick={() => jumpToTurn(tr.turnId)}>
                      <Crosshair className="size-3.5" />
                      <span>定位</span>
                    </Button>
                    {isRun ? (
                      <Button
                        variant="secondary"
                        size="sm"
                        data-stop-track-job={tr.jobId}
                        onClick={() => void handleStopTrack(tr.jobId, tr.jobKey, tr.label)}
                      >
                        <Square className="size-3 fill-current" />
                        <span>停止</span>
                      </Button>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ) : null}

      {/* 排队气泡：支持原地改词与撤回 */}
      {queued.length > 0 ? (
        <section aria-label="排队中的消息" className="flex flex-col gap-2">
          {queued.map((item) => {
            const isEditing = editingQueueId === item.id;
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
                        onClick={() => void handleWithdrawQueue(item.id)}
                      >
                        <Undo2 className="size-3.5" />
                        <span>撤回</span>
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
                      className="v2-focus h-(--v2-ctl-md) min-w-[160px] flex-1 rounded-ctl border border-line bg-surface px-3 text-[13px] text-ink outline-none pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
                    />
                    <Button
                      variant="brand"
                      size="sm"
                      onClick={() => void handleSaveQueueEdit(item.id)}
                    >
                      保存
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setEditingQueueId(null)}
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
            onCompositionStart={() => {
              composingRef.current = true;
            }}
            onCompositionEnd={() => {
              composingRef.current = false;
            }}
            onKeyDown={(e) => {
              if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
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
