/**
 * 普通话题主视图（TopicPage，/topics/:id）：
 * - 统一单行页头 + 托管边界切换（交回负责人托管 / 我来接管）+ 静默共创右分屏入口；
 * - 统一 7 态过程卡、检查点步骤计划、内联 5 级问题卡、待附入共创背景提示条；
 * - IME 安全输入框 + 统一底部配置栏。
 */
import * as React from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  Archive,
  ArrowRightLeft,
  Check,
  ChevronRight,
  GitBranch,
  Loader2,
  Pin,
  Send,
  Sparkles,
} from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK } from '@v2/shared';
import {
  usePendingQuestionIds,
  useProject,
  useStore,
  useTopic,
} from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { buildProjectPath } from '../../routeTable';
import { canBranchFromTopic, saveBranchDraft } from '../branch/branchLogic';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatDurationSeconds } from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import {
  FailoverBar,
  ModelConfigBar,
  SessionChip,
} from '../runtime/SharedBars';
import { useWorkspace, useWorkspaceVersion } from '../runtime/WorkspaceContext';

export function TopicPage(): React.ReactElement {
  useWorkspaceVersion();
  const { id: topicId = '' } = useParams<{ id: string }>();
  const store = useStore();
  const navigate = useNavigate();
  const topic = useTopic(topicId);
  const parentProject = useProject(topic?.project_id ?? undefined);
  const pendingQuestionIds = usePendingQuestionIds();
  const { engine, hubClient } = useWorkspace();

  const [inputText, setInputText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const [notesOpen, setNotesOpen] = React.useState(false);
  const [stepsOpen, setStepsOpen] = React.useState(true);
  const composingRef = React.useRef(false);

  if (!topic) {
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">未找到该话题</h1>
        <p className="m-0 text-[13px] text-ink-2">
          话题「{topicId}」尚未同步到当前工作台，你可以回到驾驶舱或按 T 号重新定位。
        </p>
        <div>
          <Button variant="secondary" size="sm" onClick={() => navigate('/')}>
            回到驾驶舱
          </Button>
        </div>
      </div>
    );
  }

  const look = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;
  const turns = engine.getTopicTurns(topic.id);
  const extra = engine.getTopicExtra(topic.id);
  const branch = engine.getBranchForOrigin(topic.id);
  const topicQuestions = pendingQuestionIds.filter(
    (qid) => store.getEntity('question', qid)?.topic_id === topic.id,
  );
  const branchAllowed = canBranchFromTopic({
    kind: 'topic',
    readonlyReason: extra.readonlyReason,
    branchState: null,
    supportsBranch: extra.canBranch,
  });

  const handleOpenBranchSplit = (excerpt?: string): void => {
    const cleanExcerpt = excerpt ?? topic.summary ?? '';
    saveBranchDraft({
      originTopicId: topic.id,
      originNumber: topic.number,
      excerpt: cleanExcerpt,
      createdAt: Math.floor(Date.now() / 1000),
    });
    engine.openOrCreateBranch(topic.id, cleanExcerpt);
    const isWide =
      typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia('(min-width: 1024px)').matches
        : true;
    store.openRightRail('branch', topic.id, {
      title: topic.number ? `T${topic.number} 静默共创` : '静默共创',
      splitMode: isWide,
      meta: { originTopicId: topic.id, topicNumber: topic.number },
    });
  };

  const handleSend = async (e?: React.FormEvent): Promise<void> => {
    e?.preventDefault();
    const clean = inputText.trim();
    if (!clean || sending || extra.readonlyReason) return;
    setSending(true);
    try {
      await engine.sendMessage(topic.id, clean, { switchToOwner: topic.custody === 'lead' });
      setInputText('');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleStopTurn = async (jobId: string, jobKey: string): Promise<void> => {
    try {
      await engine.stopRunByJobId(topic.id, jobId, jobKey);
      toast.success('已停止当前轮次');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '停止失败');
    }
  };

  return (
    <div data-topic-page={topic.id} className="flex flex-col gap-4 pb-8">
      {/* 统一页头：首行元信息与操作，次行通栏标题防止分屏下出现两字孤行 */}
      <header className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-4 shadow-hairline">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {topic.number ? (
              <span className="inline-flex h-6 items-center rounded-chip border border-line-strong bg-inset px-2 font-mono text-[12px] font-semibold text-brand-ink tabular-nums">
                T{topic.number}
              </span>
            ) : null}
            <Badge tone={look.tone}>{look.word}</Badge>
            <Badge tone={topic.custody === 'lead' ? 'neutral' : 'brand'}>
              {topic.custody === 'lead' ? '负责人托管' : '我在手'}
            </Badge>
            {parentProject ? (
              <button
                type="button"
                onClick={() => navigate(buildProjectPath(parentProject.id))}
                className="v2-focus cursor-pointer rounded-chip border border-line bg-page px-2 py-0.5 text-[12px] text-ink-2 hover:bg-hover hover:text-ink"
              >
                {parentProject.title}
              </button>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {branchAllowed ? (
              <Button
                variant="secondary"
                size="sm"
                data-open-branch-split="true"
                onClick={() => handleOpenBranchSplit()}
              >
                <GitBranch className="size-3.5" />
                <span>{branch?.state === 'exploring' ? '继续共创分屏' : '开启静默共创'}</span>
              </Button>
            ) : null}
            <SessionChip scopeKey={topic.id} targetId={topic.id} />
            <Button
              variant="quiet"
              size="sm"
              title={topic.pinned_at ? '取消置顶' : '置顶话题'}
              onClick={() => void engine.togglePin(topic.id, !topic.pinned_at)}
            >
              <Pin className={cn('size-3.5', topic.pinned_at && 'text-brand-ink')} />
            </Button>
            {parentProject && parentProject.mode === 'project' ? (
              <Button
                variant="quiet"
                size="sm"
                onClick={() =>
                  void engine
                    .setTopicCustody(topic.id, topic.custody === 'lead' ? 'owner' : 'lead')
                    .then(() =>
                      toast.success(
                        topic.custody === 'lead' ? '已转为我来亲管' : '已交回负责人托管',
                      ),
                    )
                }
              >
                <ArrowRightLeft className="size-3.5" />
                <span>{topic.custody === 'lead' ? '我来接管' : '交回托管'}</span>
              </Button>
            ) : null}
            <Button
              variant="quiet"
              size="sm"
              onClick={() =>
                void engine.setTopicDesk(topic.id, false, 'owner').then(() => {
                  toast.success('已结案收起', {
                    action: {
                      label: '撤销',
                      onClick: () => {
                        void engine.setTopicDesk(topic.id, true);
                      },
                    },
                  });
                })
              }
            >
              <Archive className="size-3.5" />
              <span>结案</span>
            </Button>
          </div>
        </div>

        <h1 className="m-0 text-[18px] font-semibold leading-snug text-ink">
          {topic.title || '未命名话题'}
        </h1>

        {/* 检查点步骤计划 */}
        {extra.steps.length > 0 ? (
          <div className="border-t border-line pt-2.5">
            <button
              type="button"
              aria-expanded={stepsOpen}
              onClick={() => setStepsOpen((v) => !v)}
              className="v2-focus inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-[12px] font-medium text-ink-3 hover:text-ink"
            >
              <ChevronRight
                className={cn(
                  'size-3.5 transition-transform duration-(--v2-dur-color)',
                  stepsOpen && 'rotate-90',
                )}
              />
              <span>
                步骤计划（{extra.steps.filter((s) => s.status === 'done').length}/{extra.steps.length}）
              </span>
            </button>
            {stepsOpen ? (
              <div className="mt-2 grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                {extra.steps.map((step, idx) => (
                  <div
                    key={step.title}
                    className="flex items-center gap-2 rounded-chip border border-line bg-page px-2.5 py-1.5 text-[12px]"
                  >
                    {step.status === 'done' ? (
                      <Check className="size-3.5 shrink-0 text-ok-ink" />
                    ) : step.status === 'doing' ? (
                      <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" />
                    ) : (
                      <span className="inline-flex size-3.5 shrink-0 items-center justify-center font-mono text-[10px] text-ink-3">
                        {idx + 1}
                      </span>
                    )}
                    <span className={cn('truncate', step.status === 'done' ? 'text-ink-3' : 'text-ink')}>
                      {step.title}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}
      </header>

      <FailoverBar scopeKey={topic.id} />

      {topicQuestions.map((qid) => (
        <QuestionCard key={qid} questionId={qid} />
      ))}

      {/* 对话流 */}
      <section aria-label="话题对话" className="flex flex-col gap-3">
        {turns.length === 0 ? (
          <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
            还没有对话记录，在下方输入第一句话即可开始。
          </div>
        ) : (
          turns.map((turn) => (
            <article
              key={turn.id}
              className={cn(
                'flex flex-col gap-2.5 rounded-card border p-4',
                turn.role === 'owner'
                  ? 'border-owner-line bg-owner-bg'
                  : 'border-line bg-surface shadow-hairline',
              )}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
                <div className="v2-meta-row">
                  <span className="font-medium text-ink-2">
                    {turn.role === 'owner' ? '你' : 'Covey'}
                  </span>
                  {turn.replyQuote ? (
                    <span>
                      {turn.replyQuote.speaker === 'owner'
                        ? `回你 ${turn.replyQuote.timeLabel}`
                        : `同步进展 ${turn.replyQuote.timeLabel}`}
                      {turn.replyQuote.excerpt ? `「${turn.replyQuote.excerpt}」` : ''}
                    </span>
                  ) : null}
                </div>

                {turn.role === 'agent' && branchAllowed ? (
                  <button
                    type="button"
                    onClick={() => handleOpenBranchSplit(turn.text.slice(0, 260))}
                    className="v2-focus inline-flex cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-1.5 py-0.5 text-[11px] text-ink-3 hover:bg-hover hover:text-brand-ink"
                  >
                    <GitBranch className="size-3" />
                    <span>从这轮开共创</span>
                  </button>
                ) : null}
              </div>

              {turn.status === 'running' || turn.status === 'queued' ? (
                <ProcessCard
                  turn={turn}
                  onStop={(jid, jkey) => void handleStopTurn(jid, jkey)}
                  onOpenRuntime={() =>
                    store.openRightRail('runtime', topic.id, { title: '运行监视' })
                  }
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
                  onRetry={() => {
                    toast.success('已发起重试');
                  }}
                />
              ) : null}

              {turn.metrics ? (
                <div className="v2-meta-row border-t border-line pt-2 text-[11px] text-ink-3">
                  <span>{turn.metrics.modelLabel}</span>
                  <span>用时 {formatDurationSeconds(turn.metrics.elapsedSec)}</span>
                  {turn.metrics.cacheHitPct !== undefined ? (
                    <span>缓存命中 {turn.metrics.cacheHitPct}%</span>
                  ) : null}
                  {turn.metrics.speedTokPerSec ? (
                    <span>{turn.metrics.speedTokPerSec} tok/s</span>
                  ) : null}
                </div>
              ) : null}
            </article>
          ))
        )}
      </section>

      {/* 待附入的共创并回背景提示条（<PendingBranchBanner />） */}
      {extra.pendingBranchNotes.length > 0 ? (
        <div
          data-pending-branch-banner="true"
          className="rounded-ctl border border-brand-line bg-brand-tint/60 px-3.5 py-2.5 text-[12px]"
        >
          <button
            type="button"
            aria-expanded={notesOpen}
            onClick={() => setNotesOpen((v) => !v)}
            className="v2-focus flex w-full cursor-pointer items-center justify-between gap-2 border-0 bg-transparent p-0 text-left font-medium text-brand-ink"
          >
            <span className="inline-flex items-center gap-1.5">
              <Sparkles className="size-3.5 shrink-0" />
              <span>
                已附入 {extra.pendingBranchNotes.length} 条共创背景，下一轮发送时自动带上
              </span>
            </span>
            <ChevronRight
              className={cn(
                'size-3.5 transition-transform duration-(--v2-dur-color)',
                notesOpen && 'rotate-90',
              )}
            />
          </button>
          {notesOpen ? (
            <div className="mt-2 flex flex-col gap-2 border-t border-brand-line/60 pt-2 text-ink-2">
              {extra.pendingBranchNotes.map((note) => (
                <div key={note.id} className="rounded-chip bg-surface px-2.5 py-2">
                  <div className="flex items-center justify-between gap-2 text-[11px] font-medium text-ink">
                    <span>{note.sourceTitle}</span>
                    <Badge tone={note.kind === 'merge' ? 'brand' : 'neutral'}>
                      {note.kind === 'merge' ? '共创结论' : '不采纳参考'}
                    </Badge>
                  </div>
                  <p className="mt-1 mb-0 whitespace-pre-wrap text-[12px] text-ink-2">
                    {note.text}
                  </p>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      {/* 输入区 + 统一底部配置栏 */}
      {extra.readonlyReason ? (
        <div className="rounded-ctl border border-line bg-page px-4 py-3 text-[13px] text-ink-3">
          当前话题只读：{extra.readonlyReason}
        </div>
      ) : (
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
              placeholder="继续和 Covey 对话，或在运行中直接补充说明…"
              className="v2-focus h-(--v2-ctl-md) min-w-0 flex-1 rounded-ctl border border-line bg-field px-3 text-[14px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
            />
            <Button type="submit" variant="brand" size="md" disabled={sending || !inputText.trim()}>
              <Send className="size-3.5" />
              <span>发送</span>
            </Button>
          </div>
          <ModelConfigBar scopeKey={topic.id} />
        </form>
      )}
    </div>
  );
}
