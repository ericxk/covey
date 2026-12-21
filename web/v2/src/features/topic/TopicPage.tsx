/**
 * 普通话题主视图（TopicPage，/topics/:id）：
 * - 缺失本地实体时按需只读调用 hubClient.getTopic() 载入冷话题（不推高 EntityStore seq），支持失败重试；
 * - 向 canBranchFromTopic 传入真实 branchState 守住已舍弃（discarded）写锁，并接入 sanitizeBranchUrlParams；
 * - 统一托管切换、真实 recover 重试、页内改名、长标题防溢出 break-words 与手机 >= 44px 热区。
 */
import * as React from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  Archive,
  ArrowRightLeft,
  Check,
  ChevronRight,
  GitBranch,
  Loader2,
  Pencil,
  Pin,
  RotateCcw,
  Send,
  Sparkles,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK, type TopicEntity } from '@v2/shared';
import {
  usePendingQuestionIds,
  useProject,
  useQuestion,
  useStore,
  useTopic,
} from '@v2/store';
import { Badge, Button, cn, Input, Skeleton } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { buildProjectPath } from '../../routeTable';
import {
  canBranchFromTopic,
  sanitizeBranchUrlParams,
  saveBranchDraft,
  truncateByCodePoints,
} from '../branch/branchLogic';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatDurationSeconds } from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import { useImeGuard, useTopicCustodyToggle } from '../runtime/sharedHelpers';
import { useTopicTurns } from '../runtime/storeHooks';
import {
  FailedOpsRetryBar,
  FailoverBar,
  ModelConfigBar,
  SessionChip,
} from '../runtime/SharedBars';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';

const TopicQuestionItem = React.memo(function TopicQuestionItem({
  questionId,
  topicId,
}: {
  questionId: string;
  topicId: string;
}): React.ReactElement | null {
  const q = useQuestion(questionId);
  if (!q || q.topic_id !== topicId) return null;
  return <QuestionCard questionId={questionId} />;
});

export function TopicPage(): React.ReactElement {
  const { id: topicId = '' } = useParams<{ id: string }>();
  const cacheEpoch = useWorkspaceScope('cache:epoch');
  useWorkspaceScope(`turns:${topicId}`);
  useWorkspaceScope(`extra:${topicId}`);
  useWorkspaceScope(`branch:${topicId}`);
  useWorkspaceScope(`topic:${topicId}`);

  const location = useLocation();
  const store = useStore();
  const navigate = useNavigate();
  const storeTopic = useTopic(topicId);
  const { engine, hubClient } = useWorkspace();
  const { busyTopicId, toggleCustody } = useTopicCustodyToggle();
  const ime = useImeGuard();
  const renameIme = useImeGuard();

  const prefetchedFromState =
    (location.state as { prefetchedTopic?: TopicEntity } | null)?.prefetchedTopic ?? null;
  const initialRemote =
    prefetchedFromState && prefetchedFromState.id === topicId
      ? prefetchedFromState
      : engine.getCachedTopic(topicId);

  const [remoteTopic, setRemoteTopic] = React.useState<TopicEntity | null>(initialRemote);
  const [loadingRemote, setLoadingRemote] = React.useState(false);
  // 绑定 topicId 防冷话题 A 报错或重试后切换冷话题 B 首帧误闪旧状态
  const [remoteErrorState, setRemoteErrorState] = React.useState<{
    topicId: string;
    message: string;
  } | null>(null);
  const [remoteRetryState, setRemoteRetryState] = React.useState<{
    topicId: string;
    count: number;
  }>({ topicId, count: 0 });
  const remoteError = remoteErrorState?.topicId === topicId ? remoteErrorState.message : null;
  const remoteRetryCount = remoteRetryState.topicId === topicId ? remoteRetryState.count : 0;
  const liveTopicTurns = useTopicTurns(topicId);
  void liveTopicTurns;

  React.useEffect(() => {
    const stateTopic =
      (location.state as { prefetchedTopic?: TopicEntity } | null)?.prefetchedTopic ?? null;
    if (stateTopic && stateTopic.id === topicId) {
      setRemoteTopic(stateTopic);
      setRemoteErrorState((cur) => (cur?.topicId === topicId ? null : cur));
      return;
    }
    const cached = engine.getCachedTopic(topicId);
    setRemoteTopic(cached);
    setRemoteErrorState((cur) => (cur?.topicId === topicId ? null : cur));
  }, [cacheEpoch, engine, location.state, topicId]);

  // 本地 EntityStore 未命中时按需只读拉取冷话题（不把 remoteTopic 入依赖防冷切冷中止重发，不污染 seq）
  React.useEffect(() => {
    void cacheEpoch;
    if (storeTopic || !topicId) {
      setLoadingRemote(false);
      setRemoteErrorState((cur) => (cur?.topicId === topicId ? null : cur));
      return undefined;
    }
    const stateTopic =
      (location.state as { prefetchedTopic?: TopicEntity } | null)?.prefetchedTopic ?? null;
    if (
      remoteRetryCount === 0 &&
      ((stateTopic && stateTopic.id === topicId) || engine.getCachedTopic(topicId))
    ) {
      setLoadingRemote(false);
      return undefined;
    }
    if (engine.isDemoOrMock()) return undefined;

    const ctrl = new AbortController();
    setLoadingRemote(true);
    setRemoteErrorState((cur) => (cur?.topicId === topicId ? null : cur));
    engine
      .loadTopic(topicId, ctrl.signal)
      .then((found) => {
        if (ctrl.signal.aborted) return;
        if (found) {
          setRemoteTopic(found);
        } else {
          setRemoteErrorState({ topicId, message: '找不到该话题的记录' });
        }
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setRemoteErrorState({
          topicId,
          message: err instanceof Error ? err.message : '加载话题失败',
        });
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoadingRemote(false);
      });
    return () => ctrl.abort();
  }, [cacheEpoch, engine, location.state, remoteRetryCount, storeTopic, topicId]);

  React.useEffect(() => {
    void cacheEpoch;
    if (!topicId) return undefined;
    const ctrl = new AbortController();
    void engine.loadTopicTurns(topicId, ctrl.signal);
    return () => ctrl.abort();
  }, [cacheEpoch, engine, topicId]);

  const cachedRemote = remoteTopic?.id === topicId ? remoteTopic : engine.getCachedTopic(topicId);
  // 若稀疏 delta 先抵达且标题/编号尚未补全，保留冷话题已拉到的标题与 T 号防抹空
  const topic: TopicEntity | null = storeTopic
    ? cachedRemote
      ? {
          ...cachedRemote,
          ...storeTopic,
          title: storeTopic.title || cachedRemote.title,
          number: storeTopic.number ?? cachedRemote.number,
          summary: storeTopic.summary ?? cachedRemote.summary,
        }
      : storeTopic
    : cachedRemote;
  const parentProject = useProject(topic?.project_id ?? undefined);
  const pendingQuestionIds = usePendingQuestionIds();

  // 解析共创跳转参数（严格忽略 URL 中的 excerpt 字段防注入）
  const branchParams = React.useMemo(
    () => sanitizeBranchUrlParams(location.search),
    [location.search],
  );

  const [inputText, setInputText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const [notesOpen, setNotesOpen] = React.useState(false);
  const [stepsOpen, setStepsOpen] = React.useState(true);
  const [retryingJobId, setRetryingJobId] = React.useState<string | null>(null);
  const [renaming, setRenaming] = React.useState(false);
  const [renameDraft, setRenameDraft] = React.useState('');
  const [renameBusy, setRenameBusy] = React.useState(false);

  const awaitingRemoteFetch = Boolean(
    !topic && topicId && !engine.isDemoOrMock() && !remoteError,
  );

  if (!topic) {
    if (loadingRemote || awaitingRemoteFetch) {
      return (
        <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-20 w-full" />
        </div>
      );
    }
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">未找到该话题</h1>
        <p className="m-0 text-[13px] text-ink-2">
          {remoteError
            ? `加载话题「${topicId}」失败：${remoteError}`
            : `暂时查不到话题「${topicId}」，你可以重试加载或回到驾驶舱按 T 号重新定位。`}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() =>
              setRemoteRetryState((cur) => ({
                topicId,
                count: cur.topicId === topicId ? cur.count + 1 : 1,
              }))
            }
          >
            <RotateCcw className="size-3.5" />
            <span>重新加载</span>
          </Button>
          <Button variant="quiet" size="sm" onClick={() => navigate('/')}>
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

  // 传入真实 branchState：一旦分支已舍弃（discarded），禁用所有静默共创入口，彻底守住写锁
  const branchAllowed = canBranchFromTopic({
    kind: 'topic',
    readonlyReason: extra.readonlyReason,
    branchState: branch?.state ?? null,
    supportsBranch: extra.canBranch,
  });

  const handleOpenBranchSplit = (excerpt?: string): void => {
    if (!branchAllowed) return;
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
    const wasLead = topic.custody === 'lead';
    try {
      await engine.sendMessage(topic.id, clean, { switchToOwner: wasLead });
      setInputText('');
      if (wasLead) {
        toast.success('已发送消息，话题自动转为我在手');
      }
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

  const handleRetryTurn = async (jobId: string): Promise<void> => {
    if (!jobId || retryingJobId) return;
    setRetryingJobId(jobId);
    try {
      await engine.recoverTurn(topic.id, jobId, 'retry');
      toast.success('已发起重试');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '重试失败');
    } finally {
      setRetryingJobId(null);
    }
  };

  const handleSaveRename = async (): Promise<void> => {
    const clean = renameDraft.trim();
    if (!clean || renameBusy) return;
    setRenameBusy(true);
    try {
      await engine.renameTopic(topic.id, clean);
      setRenaming(false);
      toast.success('已更新话题标题');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '改名失败');
    } finally {
      setRenameBusy(false);
    }
  };

  return (
    <div data-topic-page={topic.id} className="flex flex-col gap-4 pb-8">
      {/* 统一页头：首行元信息与操作，次行通栏标题（break-words 防长词溢出） */}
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
                className="v2-focus cursor-pointer rounded-chip border border-line bg-page px-2 py-0.5 text-[12px] text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
              >
                {parentProject.title}
              </button>
            ) : null}
            {branchParams.from ? (
              <Badge tone="neutral">来自来源上下文</Badge>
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
                <span>
                  {branch?.state === 'exploring'
                    ? '继续共创分屏'
                    : branch?.state === 'merged'
                      ? '查看已并回共创'
                      : '开启静默共创'}
                </span>
              </Button>
            ) : branch?.state === 'discarded' ? (
              <Badge tone="neutral" data-branch-discarded-badge="true">
                共创已舍弃
              </Badge>
            ) : null}
            <SessionChip scopeKey={topic.id} targetId={topic.id} />
            <Button
              variant="quiet"
              size="sm"
              title={topic.pinned_at ? '取消置顶' : '置顶话题'}
              onClick={() =>
                void engine.togglePin(topic.id, !topic.pinned_at).catch((err) => {
                  toast.error(err instanceof Error ? err.message : '切换置顶失败');
                })
              }
            >
              <Pin className={cn('size-3.5', topic.pinned_at && 'text-brand-ink')} />
            </Button>
            {parentProject && parentProject.mode === 'project' ? (
              <Button
                variant="quiet"
                size="sm"
                disabled={busyTopicId === topic.id}
                onClick={() => void toggleCustody(topic.id, topic.custody)}
              >
                <ArrowRightLeft className="size-3.5" />
                <span>{topic.custody === 'lead' ? '我来接管' : '交回托管'}</span>
              </Button>
            ) : null}
            <Button
              variant="quiet"
              size="sm"
              onClick={() =>
                void engine
                  .setTopicDesk(topic.id, false, 'owner')
                  .then(() => {
                    toast.success('已结案收起', {
                      action: {
                        label: '撤销',
                        onClick: () => {
                          void engine.setTopicDesk(topic.id, true).catch((err) => {
                            toast.error(err instanceof Error ? err.message : '撤销结案失败');
                          });
                        },
                      },
                    });
                  })
                  .catch((err) => {
                    toast.error(err instanceof Error ? err.message : '结案失败');
                  })
              }
            >
              <Archive className="size-3.5" />
              <span>结案</span>
            </Button>
          </div>
        </div>

        {renaming ? (
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={renameDraft}
              onChange={(e) => setRenameDraft(e.target.value)}
              onCompositionStart={renameIme.onCompositionStart}
              onCompositionEnd={renameIme.onCompositionEnd}
              onKeyDown={(e) => {
                if (renameIme.isComposing(e)) return;
                if (e.key === 'Enter') {
                  e.preventDefault();
                  void handleSaveRename();
                } else if (e.key === 'Escape') {
                  setRenaming(false);
                }
              }}
              aria-label="修改话题标题"
              className="max-w-[420px] flex-1"
            />
            <Button
              variant="brand"
              size="sm"
              disabled={renameBusy || !renameDraft.trim()}
              onClick={() => void handleSaveRename()}
            >
              <Check className="size-3.5" />
              <span>保存</span>
            </Button>
            <Button variant="quiet" size="sm" onClick={() => setRenaming(false)}>
              <X className="size-3.5" />
            </Button>
          </div>
        ) : (
          <div className="flex items-start justify-between gap-2">
            <h1 className="m-0 min-w-0 flex-1 break-words text-[18px] font-semibold leading-snug text-ink">
              {topic.title || '未命名话题'}
            </h1>
            <Button
              variant="quiet"
              size="sm"
              aria-label="修改话题标题"
              title="修改话题标题"
              onClick={() => {
                setRenameDraft(topic.title || '');
                setRenaming(true);
              }}
            >
              <Pencil className="size-3.5" />
            </Button>
          </div>
        )}

        {/* 检查点步骤计划 */}
        {extra.steps.length > 0 ? (
          <div className="border-t border-line pt-2.5">
            <button
              type="button"
              aria-expanded={stepsOpen}
              onClick={() => setStepsOpen((v) => !v)}
              className="v2-focus inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-[12px] font-medium text-ink-3 hover:text-ink pointer-coarse:min-h-(--v2-hit)"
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

      <FailedOpsRetryBar />
      <FailoverBar scopeKey={topic.id} />

      {pendingQuestionIds.map((qid) => (
        <TopicQuestionItem key={qid} questionId={qid} topicId={topic.id} />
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
                    onClick={() => handleOpenBranchSplit(truncateByCodePoints(turn.text, 260).text)}
                    className="v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-2 py-0.5 text-[11px] text-ink-3 hover:bg-hover hover:text-brand-ink pointer-coarse:min-h-(--v2-hit)"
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
                  retrying={retryingJobId === turn.jobId}
                  onRetry={(t) => void handleRetryTurn(t.jobId)}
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

      {/* 待附入的共创并回背景提示条 */}
      {extra.pendingBranchNotes.length > 0 ? (
        <div
          data-pending-branch-banner="true"
          className="rounded-ctl border border-brand-line bg-brand-tint/60 px-3.5 py-2.5 text-[12px]"
        >
          <button
            type="button"
            aria-expanded={notesOpen}
            onClick={() => setNotesOpen((v) => !v)}
            className="v2-focus flex w-full cursor-pointer items-center justify-between gap-2 border-0 bg-transparent p-0 text-left font-medium text-brand-ink pointer-coarse:min-h-(--v2-hit)"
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
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              onKeyDown={(e) => {
                if (ime.guardFormEnter(e)) return;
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
