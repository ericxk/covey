/**
 * Covey 2.0 任务详情页（TopicPage，/topics/:id）：
 * - 按需加载话题轮次（同步写入 turns / checkpoints / questions），同代与跨代重取 bootstrap 均自动刷新；
 * - 一条任务渲染用户 + 回复双气泡；补充消息按 merged_into_job_id 标“已补充进 #N”，撤回排队走 stop { job_id }；
 * - 完整挂载直接答题问题卡（含 open / submitting / uncertain / 已结单行收敛与草稿复制）；
 * - 呈现 page_op 收件进度（已收下 → 在办 → 结果），区分 503 原号重试与 failed/expired 新号重试；
 * - 停并重改通过 page_op 与轮次状态等真正停下后再按原话题回填，停止未结前保持 isStopping 为真。
 */
import * as React from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  Clock,
  ExternalLink,
  Loader2,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';
import { formatHubErrorMessage } from '@v2/net';
import { STATE_LOOK, type PageOpEntity, type TopicEntity, type TurnEntity } from '@v2/shared';
import {
  useAccountIds,
  useProject,
  useStore,
  useTopic,
  useTopicPageOpIds,
  useTopicQuestionIds,
  useTopicTone,
} from '@v2/store';
import { Badge, Button, cn, Skeleton } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatClockTime, formatDurationSeconds } from '../runtime/liveStages';
import { describeTurnStatus, extractNumericJobIdFromTurn } from '../runtime/onlineDetail';
import { ProcessCard } from '../runtime/ProcessCard';
import { FailedOpsRetryBar, PageOpsBar, type RetriedOpSummary } from '../runtime/SharedBars';
import { useEntitiesByIds, useTopicTurns } from '../runtime/storeHooks';
import { useIsStopping, useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import {
  evaluateStopRecallOutcome,
  formatObservedModelName,
  hasActiveStopPageOp,
  type PendingStopRecall,
} from './composerLogic';
import { clearDraftAfterRetriedOp, topicDraftStore } from './composerDrafts';
import { ParallelDelegationCard, SiblingTopicPager } from './SiblingDelegation';
import { TopicComposer } from './TopicComposer';
import { TurnActionBar } from './TurnActionBar';
import { mergeQuotedTextIntoDraft } from './turnActionsLogic';

const TurnConversationBlock = React.memo(function TurnConversationBlock({
  turn,
  topicNumber,
  topicTitle,
  oldPageUrl,
  hideStopButton,
  onStop,
  onWithdraw,
  onRetry,
  onLoadSteps,
  onQuoteFollowUp,
  stepsLoaded,
  isRetrying,
  isWithdrawing,
}: {
  turn: TurnEntity;
  topicNumber?: number | null;
  topicTitle?: string | null;
  oldPageUrl?: string | null;
  hideStopButton: boolean;
  onStop: (jobId: string, jobKey: string, seenStatus: string) => void;
  onWithdraw: (jobId: string, seenStatus: string) => void;
  onRetry: (jobId: string, seenStatus: string) => void;
  onLoadSteps: (jobKey: string) => Promise<number>;
  onQuoteFollowUp: (quoteBlock: string) => void;
  stepsLoaded: boolean;
  isRetrying: boolean;
  isWithdrawing: boolean;
}): React.ReactElement {
  const { hubClient } = useWorkspace();
  const statusInfo = describeTurnStatus(turn);
  const numericJobId = extractNumericJobIdFromTurn(turn);
  const userText = typeof turn.user_text === 'string' ? turn.user_text.trim() : '';
  const replyText = typeof turn.text === 'string' ? turn.text.trim() : '';
  const timeText = formatClockTime(turn.created_at || turn.started_at || turn.updated_at);
  const formattedModel = turn.model?.trim() ? formatObservedModelName(turn.model) : '';
  const elapsedSec =
    typeof turn.finished_at === 'number' &&
    typeof turn.started_at === 'number' &&
    turn.finished_at > 0 &&
    turn.started_at > 0 &&
    turn.finished_at >= turn.started_at
      ? Math.round(turn.finished_at - turn.started_at)
      : null;

  const handleStopForTurn = React.useCallback(
    (jid: string, jkey: string) => {
      onStop(jid, jkey, turn.status);
    },
    [onStop, turn.status],
  );

  // 1) 补充消息（merged_into_job_id != null）：不画停止态，仅画用户气泡并标“已补充进 #N”
  if (statusInfo.category === 'supplement') {
    return (
      <article
        data-turn-card={turn.job_key}
        data-turn-category="supplement"
        className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-(--v2-bubble-px) py-(--v2-bubble-py)"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink-2">你</span>
            <Badge tone="neutral">{statusInfo.label}</Badge>
          </div>
          {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
        </div>
        {userText ? (
          <div className="whitespace-pre-wrap break-words text-(length:--v2-body-size) leading-relaxed text-ink">
            <TopicText text={userText} hubClient={hubClient} />
          </div>
        ) : null}
      </article>
    );
  }

  // 2) 已撤回排队（never_started === true）：弱化显示用户气泡与“已撤回”
  if (statusInfo.category === 'withdrawn') {
    return (
      <article
        data-turn-card={turn.job_key}
        data-turn-category="withdrawn"
        className="flex flex-col gap-1.5 rounded-card border border-line bg-page/70 px-(--v2-bubble-px) py-(--v2-bubble-py) text-ink-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink-2">你</span>
            <Badge tone="neutral">{statusInfo.label}</Badge>
          </div>
          {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
        </div>
        {userText ? (
          <div className="whitespace-pre-wrap break-words text-[13px] text-ink-2">{userText}</div>
        ) : null}
      </article>
    );
  }

  // 3) 排队态（queued / waiting_workspace）：用户气泡 + 排队条 + 撤回排队按钮
  if (statusInfo.category === 'queued') {
    return (
      <div data-turn-card={turn.job_key} data-turn-category="queued" className="flex flex-col gap-2">
        {userText ? (
          <article className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-(--v2-bubble-px) py-(--v2-bubble-py)">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
              <span className="font-medium text-ink-2">你</span>
              {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
            </div>
            <div className="whitespace-pre-wrap break-words text-(length:--v2-body-size) leading-relaxed text-ink">
              <TopicText text={userText} hubClient={hubClient} />
            </div>
          </article>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-line bg-surface px-3.5 py-2.5 text-[12px]">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="neutral">
              <Clock className="size-3" />
              <span>{statusInfo.label}</span>
            </Badge>
            <span className="text-ink-2">
              {turn.status_message || '正在排队等待前序轮次结束'}
            </span>
            {numericJobId ? (
              <span className="font-mono text-[11px] text-ink-3 tabular-nums">#{numericJobId}</span>
            ) : null}
          </div>
          <Button
            variant="secondary"
            size="sm"
            disabled={!statusInfo.canWithdraw || !numericJobId || isWithdrawing}
            data-withdraw-job={numericJobId || ''}
            title={!numericJobId ? '等待分配任务号，暂不可撤回' : '撤回这条排队消息'}
            onClick={() => {
              if (numericJobId) onWithdraw(numericJobId, turn.status);
            }}
          >
            <Trash2 className="size-3.5" />
            <span>{isWithdrawing ? '撤回中…' : '撤回排队'}</span>
          </Button>
        </div>
      </div>
    );
  }

  // 4) 在跑 / 正在停 / 终态 / 等你 / 未知状态：用户气泡 + Covey 回复气泡双气泡呈现
  const isRunning = statusInfo.category === 'running';

  return (
    <div
      data-turn-card={turn.job_key}
      data-turn-status={turn.status}
      className="flex flex-col gap-2"
    >
      {userText ? (
        <article className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-(--v2-bubble-px) py-(--v2-bubble-py)">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
            <span className="font-medium text-ink-2">你</span>
            {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
          </div>
          <div className="whitespace-pre-wrap break-words text-(length:--v2-body-size) leading-relaxed text-ink">
            <TopicText text={userText} hubClient={hubClient} />
          </div>
        </article>
      ) : null}

      <article className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-(--v2-card-pad) shadow-hairline">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink-2">Covey</span>
            {!isRunning ? <Badge tone={statusInfo.tone}>{statusInfo.label}</Badge> : null}
            {numericJobId ? (
              <span className="font-mono text-[11px] tabular-nums">#{numericJobId}</span>
            ) : null}
          </div>

          <div className="flex items-center gap-2">
            {!isRunning && statusInfo.canRetry && numericJobId ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={isRetrying}
                data-retry-job={numericJobId}
                onClick={() => onRetry(numericJobId, turn.status)}
              >
                <RotateCcw className={cn('size-3.5', isRetrying && 'v2-spin')} />
                <span>{isRetrying ? '重试中…' : '重试'}</span>
              </Button>
            ) : null}
            {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
          </div>
        </div>

        {isRunning ? (
          <ProcessCard
            turn={turn}
            onStop={handleStopForTurn}
            hideStopButton={hideStopButton}
            onLoadSteps={onLoadSteps}
            stepsLoaded={stepsLoaded}
            oldPageUrl={oldPageUrl}
          />
        ) : null}

        {turn.failure_reason ? (
          <div className="flex items-start gap-2 rounded-ctl border border-err-line bg-err-tint px-3 py-2 text-[12px] text-err-ink">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span className="min-w-0 break-words">{turn.failure_reason}</span>
          </div>
        ) : null}

        {!isRunning && turn.status_message ? (
          <p className="m-0 break-words text-[12px] text-ink-2">{turn.status_message}</p>
        ) : null}

        {replyText ? (
          <div className="whitespace-pre-wrap break-words text-(length:--v2-body-size) leading-relaxed text-ink">
            <TopicText text={replyText} hubClient={hubClient} />
          </div>
        ) : statusInfo.isFinishingDelivery ? (
          <p className="m-0 text-[13px] text-ok-ink">已跑完，正在送出回复正文…</p>
        ) : null}

        {!isRunning ? (
          <ProcessCard
            turn={turn}
            onLoadSteps={onLoadSteps}
            stepsLoaded={stepsLoaded}
            oldPageUrl={oldPageUrl}
          />
        ) : null}

        {replyText || turn.status_message || topicNumber || numericJobId || formattedModel || elapsedSec !== null ? (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-1.5">
            <TurnActionBar
              jobKey={turn.job_key}
              jobId={numericJobId || null}
              topicNumber={topicNumber}
              topicTitle={topicTitle}
              replyText={replyText || turn.status_message || ''}
              onQuoteFollowUp={onQuoteFollowUp}
            />

            {formattedModel || elapsedSec !== null ? (
              <div className="v2-meta-row text-[11px] text-ink-3">
                {formattedModel ? (
                  <span data-turn-model={turn.job_key} title={turn.model ?? undefined}>
                    {formattedModel}
                  </span>
                ) : null}
                {elapsedSec !== null ? <span>用时 {formatDurationSeconds(elapsedSec)}</span> : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </article>
    </div>
  );
});

export function TopicPage(): React.ReactElement {
  const { id: topicId = '' } = useParams<{ id: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const store = useStore();
  const { engine, hubClient } = useWorkspace();

  const cacheEpoch = useWorkspaceScope('cache:epoch');
  useWorkspaceScope(`turns:${topicId}`);
  useWorkspaceScope(`topic:${topicId}`);

  const storeTopic = useTopic(topicId);
  const topicTone = useTopicTone(topicId);
  const turns = useTopicTurns(topicId);
  const topicQuestionIds = useTopicQuestionIds(topicId);
  const topicQuestions = useEntitiesByIds('question', topicQuestionIds);
  const topicPageOpIds = useTopicPageOpIds(topicId);
  const topicPageOps = useEntitiesByIds('page_op', topicPageOpIds);
  const accountIds = useAccountIds();
  const accounts = useEntitiesByIds('account', accountIds);

  const prefetchedTopic =
    (location.state as { prefetchedTopic?: TopicEntity } | null)?.prefetchedTopic ?? null;
  const topic: TopicEntity | null =
    storeTopic ?? (prefetchedTopic?.id === topicId ? prefetchedTopic : null);
  const project = useProject(topic?.project_id ?? undefined);

  const [loadingTopic, setLoadingTopic] = React.useState(false);
  const [loadingTurns, setLoadingTurns] = React.useState(false);
  const [loadingMore, setLoadingMore] = React.useState(false);
  const [topicError, setTopicError] = React.useState<string | null>(null);
  const [retryLoadCount, setRetryLoadCount] = React.useState(0);

  const [sendingTopics, setSendingTopics] = React.useState<ReadonlySet<string>>(() => new Set());
  const [retryingJobId, setRetryingJobId] = React.useState<string | null>(null);
  const [withdrawingJobId, setWithdrawingJobId] = React.useState<string | null>(null);
  const [pendingRecalls, setPendingRecalls] = React.useState<readonly PendingStopRecall[]>([]);
  const [recallFocusSeq, setRecallFocusSeq] = React.useState(0);

  const activeTopicIdRef = React.useRef(topicId);
  activeTopicIdRef.current = topicId;

  // 冷话题按需拉取元信息
  React.useEffect(() => {
    void cacheEpoch;
    if (!topicId || storeTopic) {
      setLoadingTopic(false);
      setTopicError(null);
      return undefined;
    }
    const ctrl = new AbortController();
    setLoadingTopic(true);
    setTopicError(null);
    engine
      .loadTopic(topicId, ctrl.signal)
      .then((found) => {
        if (ctrl.signal.aborted) return;
        if (!found) setTopicError('找不到该话题的记录');
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setTopicError(formatHubErrorMessage(err, '加载话题失败'));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoadingTopic(false);
      });
    return () => ctrl.abort();
  }, [cacheEpoch, engine, retryLoadCount, storeTopic, topicId]);

  // 每次打开话题或收到同代/跨代 bootstrap 重同步时，立即重拉轮次、检查点与历史问题卡
  React.useEffect(() => {
    void cacheEpoch;
    if (!topicId) return undefined;
    const ctrl = new AbortController();
    setLoadingTurns(true);
    engine
      .loadTopicTurns(topicId, { limit: 50, signal: ctrl.signal })
      .catch(() => {
        /* 保留已有实体与真实空态 */
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoadingTurns(false);
      });
    return () => ctrl.abort();
  }, [cacheEpoch, engine, retryLoadCount, topicId]);

  const activeRunningTurns = React.useMemo(
    () => turns.filter((t) => t.status === 'running' || t.status === 'cancel_requested'),
    [turns],
  );
  const activeRunningKeys = React.useMemo(
    () => activeRunningTurns.map((t) => t.job_key),
    [activeRunningTurns],
  );
  const activeRunningKeySig = activeRunningKeys.join('|');
  const primaryRunningTurn = React.useMemo<TurnEntity | null>(() => {
    for (let i = activeRunningTurns.length - 1; i >= 0; i -= 1) {
      if (activeRunningTurns[i].status === 'running') return activeRunningTurns[i];
    }
    return activeRunningTurns.length > 0 ? activeRunningTurns[activeRunningTurns.length - 1] : null;
  }, [activeRunningTurns]);
  const primaryRunningJobId = primaryRunningTurn
    ? extractNumericJobIdFromTurn(primaryRunningTurn)
    : '';
  const primaryStopLockKey = primaryRunningJobId || primaryRunningTurn?.job_key || topicId;
  const primaryStoppingBusy = useIsStopping(primaryStopLockKey);
  const hasInflightStopOp = React.useMemo(
    () => hasActiveStopPageOp(topicPageOps, primaryRunningJobId),
    [primaryRunningJobId, topicPageOps],
  );

  React.useEffect(() => {
    void cacheEpoch;
    if (!activeRunningKeySig) return undefined;
    const ctrl = new AbortController();
    for (const jobKey of activeRunningKeySig.split('|')) {
      if (!jobKey) continue;
      void engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500, signal: ctrl.signal }).catch(() => {
        /* ignore transient step fetch errors */
      });
    }
    return () => ctrl.abort();
  }, [activeRunningKeySig, cacheEpoch, engine]);

  const applyStopRecallDecision = React.useCallback(
    (rec: PendingStopRecall, pageOp: PageOpEntity | undefined, turn: TurnEntity | undefined): boolean => {
      const decision = evaluateStopRecallOutcome(pageOp, turn);
      if (decision.outcome === 'pending') return false;

      if (decision.outcome === 'restore') {
        topicDraftStore.restoreRecalled(rec.originTopicId, rec.text);
        if (activeTopicIdRef.current === rec.originTopicId) {
          setRecallFocusSeq((n) => n + 1);
          toast.success(decision.notice);
        } else {
          toast.info('已停止先前话题的任务，原话已存回该话题草稿');
        }
        return true;
      }

      if (decision.tone === 'error') {
        toast.error(decision.notice);
      } else if (decision.tone === 'warning') {
        toast.warning(decision.notice);
      } else {
        toast.info(decision.notice);
      }
      return true;
    },
    [],
  );

  // 持续监听待定「停并重改」对应的停止收件记录与轮次实体（切话题期间同样按原话题收口，不串填当前输入框）
  React.useEffect(() => {
    if (pendingRecalls.length === 0) return undefined;

    const resolvePending = (): void => {
      const settledKeys = new Set<string>();
      for (const rec of pendingRecalls) {
        const pageOp = rec.opId ? store.getEntity('page_op', rec.opId) : undefined;
        const turn =
          turns.find(
            (t) =>
              t.topic_id === rec.originTopicId &&
              (t.id === rec.turnId || t.job_key === rec.jobKey || extractNumericJobIdFromTurn(t) === rec.jobId),
          ) ??
          store.getEntity('turn', rec.turnId) ??
          store.getEntity('turn', rec.jobKey) ??
          store.getEntity('turn', rec.jobId);
        if (applyStopRecallDecision(rec, pageOp, turn)) {
          settledKeys.add(`${rec.originTopicId}:${rec.jobId}:${rec.opId ?? ''}`);
        }
      }
      if (settledKeys.size > 0) {
        setPendingRecalls((prev) =>
          prev.filter((r) => !settledKeys.has(`${r.originTopicId}:${r.jobId}:${r.opId ?? ''}`)),
        );
      }
    };

    resolvePending();

    const unsubs: Array<() => void> = [];
    for (const rec of pendingRecalls) {
      if (rec.opId) {
        unsubs.push(store.subscribeEntity('page_op', rec.opId, resolvePending));
      }
      for (const tid of new Set([rec.turnId, rec.jobKey, rec.jobId].filter(Boolean))) {
        unsubs.push(store.subscribeEntity('turn', tid, resolvePending));
      }
    }
    return () => {
      for (const unsub of unsubs) unsub();
    };
  }, [applyStopRecallDecision, pendingRecalls, store, topicPageOps, turns]);

  const handleLoadSteps = React.useCallback(
    (jobKey: string): Promise<number> =>
      engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 }).catch(() => 0),
    [engine],
  );

  const handleLoadOlder = async (): Promise<void> => {
    if (loadingMore || turns.length === 0) return;
    const oldest = turns[0];
    const beforeId = extractNumericJobIdFromTurn(oldest);
    if (!beforeId) return;
    setLoadingMore(true);
    try {
      await engine.loadTopicTurns(topicId, { beforeJobId: beforeId, limit: 50 });
    } catch (err) {
      toast.error(formatHubErrorMessage(err, '加载更早轮次失败'));
    } finally {
      setLoadingMore(false);
    }
  };

  const handleComposerSend = React.useCallback(
    async (originTopicId: string, text: string, delivery?: 'steer' | 'queue'): Promise<boolean> => {
      const clean = text.trim();
      if (!clean || !originTopicId || sendingTopics.has(originTopicId)) return false;
      setSendingTopics((prev) => {
        const next = new Set(prev);
        next.add(originTopicId);
        return next;
      });
      try {
        const hasRunning = activeRunningKeys.length > 0 && originTopicId === topicId;
        await engine.sendMessage(originTopicId, clean, {
          ...(hasRunning && delivery ? { delivery } : {}),
          seenStatus: topicTone,
        });
        return true;
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '发送失败'));
        return false;
      } finally {
        setSendingTopics((prev) => {
          if (!prev.has(originTopicId)) return prev;
          const next = new Set(prev);
          next.delete(originTopicId);
          return next;
        });
      }
    },
    [activeRunningKeys.length, engine, sendingTopics, topicId, topicTone],
  );

  const handleRetriedOpSuccess = React.useCallback((retried: RetriedOpSummary): void => {
    clearDraftAfterRetriedOp(retried);
  }, []);

  const handleStopPrimaryRunning = React.useCallback(async (): Promise<boolean> => {
    if (!primaryRunningTurn || !primaryRunningJobId) {
      toast.error('当前运行任务尚无有效任务号，暂不可停止');
      return false;
    }
    try {
      await engine.stopRunByJobId(topicId, primaryRunningJobId, {
        jobKey: primaryRunningTurn.job_key,
        seenStatus: primaryRunningTurn.status,
      });
      toast.success('停止请求已收下');
      return true;
    } catch (err) {
      toast.error(formatHubErrorMessage(err, '发送停止失败'));
      return false;
    }
  }, [engine, primaryRunningJobId, primaryRunningTurn, topicId]);

  const handleStopAndRecall = React.useCallback(async (): Promise<void> => {
    if (!primaryRunningTurn || !primaryRunningJobId) {
      toast.error('当前运行任务尚无有效任务号，暂不可停并重改');
      return;
    }
    const recallText =
      typeof primaryRunningTurn.user_text === 'string' ? primaryRunningTurn.user_text.trim() : '';
    if (!recallText) {
      toast.info('当前运行轮没有可回填的原话');
      return;
    }
    const originTopicId = topicId;
    const turnId = primaryRunningTurn.id;
    const jobId = primaryRunningJobId;
    const jobKey = primaryRunningTurn.job_key;
    try {
      const response = await engine.stopRunByJobId(originTopicId, jobId, {
        jobKey,
        seenStatus: primaryRunningTurn.status,
      });
      const opObj = response.result?.op as PageOpEntity | undefined;
      const opId = (opObj?.id || response.op_id || '').trim() || null;
      const rec: PendingStopRecall = {
        originTopicId,
        turnId,
        jobId,
        jobKey,
        opId,
        text: recallText,
      };
      const liveOp = opId ? store.getEntity('page_op', opId) ?? opObj : opObj;
      const liveTurn =
        store.getEntity('turn', turnId) ??
        store.getEntity('turn', jobKey) ??
        store.getEntity('turn', jobId);
      if (applyStopRecallDecision(rec, liveOp, liveTurn)) {
        return;
      }
      setPendingRecalls((prev) => [
        ...prev.filter((item) => !(item.originTopicId === originTopicId && item.jobId === jobId)),
        rec,
      ]);
      if (activeTopicIdRef.current === originTopicId) {
        toast.info('已发起停止，确认停下后将原话放回输入框');
      }
    } catch (err) {
      toast.error(formatHubErrorMessage(err, '停并重改失败'));
    }
  }, [applyStopRecallDecision, engine, primaryRunningJobId, primaryRunningTurn, store, topicId]);

  const handleStopTurn = React.useCallback(
    async (jobId: string, jobKey: string, seenStatus: string): Promise<void> => {
      try {
        await engine.stopRunByJobId(topicId, jobId, { jobKey, seenStatus });
        toast.success('停止请求已收下');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '发送停止失败'));
      }
    },
    [engine, topicId],
  );

  const handleWithdrawTurn = React.useCallback(
    async (jobId: string, seenStatus: string): Promise<void> => {
      if (withdrawingJobId) return;
      setWithdrawingJobId(jobId);
      try {
        await engine.withdrawQueuedTurn(topicId, jobId, { seenStatus });
        toast.success('撤回排队请求已收下');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '撤回排队失败'));
      } finally {
        setWithdrawingJobId((cur) => (cur === jobId ? null : cur));
      }
    },
    [engine, topicId, withdrawingJobId],
  );

  const handleRetryTurn = React.useCallback(
    async (jobId: string, seenStatus: string): Promise<void> => {
      if (retryingJobId) return;
      setRetryingJobId(jobId);
      try {
        await engine.retryTurn(topicId, jobId, { seenStatus });
        toast.success('重试请求已收下');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '发起重试失败'));
      } finally {
        setRetryingJobId((cur) => (cur === jobId ? null : cur));
      }
    },
    [engine, retryingJobId, topicId],
  );

  const handleHoldAutoAdvance = React.useCallback(
    async (token: string): Promise<boolean> => {
      try {
        await engine.submitQuestionAnswer({ mode: 'hold_auto', topicId, token });
        toast.success('已暂停该问题卡的自动推进');
        return true;
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '暂停自动推进失败'));
        return false;
      }
    },
    [engine, topicId],
  );

  const handleQuoteFollowUp = React.useCallback(
    (quoteBlock: string): void => {
      if (!topicId) return;
      const cur = topicDraftStore.get(topicId);
      topicDraftStore.set(topicId, mergeQuotedTextIntoDraft(cur, quoteBlock));
      setRecallFocusSeq((n) => n + 1);
    },
    [topicId],
  );

  const uploadBlobFn = React.useMemo(
    () =>
      typeof hubClient?.uploadBlob === 'function'
        ? (data: Blob | ArrayBuffer | Uint8Array, contentType: string) =>
            hubClient.uploadBlob(data, contentType)
        : undefined,
    [hubClient],
  );

  if (!topic && loadingTopic) {
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <Skeleton className="h-6 w-48" />
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }

  if (!topic && turns.length === 0 && topicQuestions.length === 0) {
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">未找到该话题</h1>
        <p className="m-0 text-[13px] text-ink-2">
          {topicError
            ? `加载话题「${topicId}」失败：${topicError}`
            : `暂时查不到话题「${topicId}」，可重试加载或返回任务列表。`}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setRetryLoadCount((n) => n + 1)}
          >
            <RotateCcw className="size-3.5" />
            <span>重新加载</span>
          </Button>
          <Button variant="quiet" size="sm" onClick={() => navigate('/')}>
            <ArrowLeft className="size-3.5" />
            <span>返回任务列表</span>
          </Button>
        </div>
      </div>
    );
  }

  const look = STATE_LOOK[topicTone] ?? STATE_LOOK.idle;
  const openQuestions = topicQuestions.filter((q) => q.status === 'open');
  const activeQuestions = topicQuestions.filter(
    (q) => q.status === 'open' || q.status === 'submitting' || q.status === 'uncertain',
  );
  const settledQuestions = topicQuestions.filter(
    (q) => q.status === 'answered' || q.status === 'cancelled' || q.status === 'expired',
  );
  const hasMore = engine.hasMoreTurns(topicId);
  const links = topic?.links ?? null;

  const hasPendingRecallHere = pendingRecalls.some(
    (r) => r.originTopicId === topicId && r.jobId === primaryRunningJobId,
  );
  const runningIsStopping = Boolean(
    primaryRunningTurn &&
      (primaryRunningTurn.status === 'cancel_requested' ||
        primaryStoppingBusy ||
        hasInflightStopOp ||
        hasPendingRecallHere),
  );
  const runningCanStop = Boolean(
    primaryRunningTurn &&
      primaryRunningTurn.status === 'running' &&
      primaryRunningJobId &&
      !runningIsStopping,
  );
  const runningRecallText =
    typeof primaryRunningTurn?.user_text === 'string' ? primaryRunningTurn.user_text.trim() : '';

  return (
    <div data-topic-page={topicId} className="v2-topic-stage flex flex-col gap-4">
      {/* 同专项兄弟话题居中翻页条（← 2 / 3 →） */}
      <SiblingTopicPager
        currentTopicId={topicId}
        project={project}
        custody={topic?.custody}
      />

      {/* 话题页头（手机顶栏已带 ← 列表，此处仅桌面露出 ← 任务列表消除双返回） */}
      <header className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-(--v2-card-pad) shadow-hairline">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="quiet"
              size="sm"
              className="hidden md:inline-flex"
              onClick={() => navigate('/')}
            >
              <ArrowLeft className="size-3.5" />
              <span>任务列表</span>
            </Button>
            {topic?.number ? (
              <span className="inline-flex h-6 items-center rounded-chip border border-line-strong bg-inset px-2 font-mono text-[12px] font-semibold text-brand-ink tabular-nums">
                T{topic.number}
              </span>
            ) : null}
            <Badge tone={look.tone}>{look.word}</Badge>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {links?.old_page ? (
              <a
                href={links.old_page}
                target="_blank"
                rel="noreferrer"
                className="v2-focus inline-flex h-7 items-center gap-1 rounded-ctl border border-line bg-page px-2.5 text-[12px] font-medium text-ink-2 no-underline hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
              >
                <span>旧页面</span>
                <ExternalLink className="size-3" />
              </a>
            ) : null}
            {links?.feishu ? (
              <a
                href={links.feishu}
                target="_blank"
                rel="noreferrer"
                className="v2-focus inline-flex h-7 items-center gap-1 rounded-ctl border border-line bg-page px-2.5 text-[12px] font-medium text-ink-2 no-underline hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
              >
                <span>飞书</span>
                <ExternalLink className="size-3" />
              </a>
            ) : null}
            <Button
              variant="quiet"
              size="sm"
              disabled={loadingTurns}
              onClick={() => setRetryLoadCount((n) => n + 1)}
              title="重新拉取本话题轮次与问题卡"
            >
              <RefreshCw className={cn('size-3.5', loadingTurns && 'v2-spin')} />
              <span>刷新</span>
            </Button>
          </div>
        </div>

        <h1 className="m-0 break-words text-[18px] font-semibold leading-snug text-ink">
          {topic?.title || (topic?.number ? `T${topic.number}` : topicId)}
        </h1>
      </header>

      {/* 传输层失败原号重试条 + 服务端 page_op 收件进度条 */}
      <FailedOpsRetryBar onRetrySuccess={handleRetriedOpSuccess} />
      <PageOpsBar
        topicId={topicId}
        feishuUrl={links?.feishu}
        oldPageUrl={links?.old_page}
        onRetrySuccess={handleRetriedOpSuccess}
      />

      {/* 同专项并行子话题委派进度卡（无同专项关联话题时自动不占空间） */}
      <ParallelDelegationCard currentTopicId={topicId} project={project} />

      {/* 对话流与问题卡外包留白容器：运行态加足底边距防止粘性提示条视觉压字 */}
      <div
        className={cn(
          'flex flex-col gap-4',
          activeRunningTurns.length > 0 ? 'pb-12' : 'pb-6',
        )}
      >
        {/* 对话流（按时间先后排列） */}
        <section aria-label="任务对话" className="flex flex-col gap-(--v2-stream-gap)">
          {hasMore ? (
            <div className="flex justify-center">
              <Button
                variant="secondary"
                size="sm"
                disabled={loadingMore}
                onClick={() => void handleLoadOlder()}
              >
                {loadingMore ? <Loader2 className="v2-spin size-3.5" /> : null}
                <span>{loadingMore ? '正在加载更早轮次…' : '加载更早轮次'}</span>
              </Button>
            </div>
          ) : null}

          {turns.length === 0 && loadingTurns ? (
            <div className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-4">
              <Skeleton className="h-5 w-32" />
              <Skeleton className="h-16 w-full" />
            </div>
          ) : turns.length === 0 ? (
            <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
              当前还没有同步到本话题的任务记录，可在下方直接发一句话继续。
            </div>
          ) : (
            turns.map((turn) => {
              const jid = extractNumericJobIdFromTurn(turn);
              return (
                <TurnConversationBlock
                  key={turn.id}
                  turn={turn}
                  topicNumber={topic?.number}
                  topicTitle={topic?.title}
                  oldPageUrl={links?.old_page}
                  hideStopButton={Boolean(
                    primaryRunningTurn && turn.job_key === primaryRunningTurn.job_key,
                  )}
                  onStop={handleStopTurn}
                  onWithdraw={handleWithdrawTurn}
                  onRetry={handleRetryTurn}
                  onLoadSteps={handleLoadSteps}
                  onQuoteFollowUp={handleQuoteFollowUp}
                  stepsLoaded={engine.hasLoadedTurnSteps(turn.job_key)}
                  isRetrying={Boolean(jid && retryingJobId === jid)}
                  isWithdrawing={Boolean(jid && withdrawingJobId === jid)}
                />
              );
            })
          )}
        </section>

        {/* 已结/已收起问题卡（单行收敛 + 别处抢答草稿复制 + 托管停下/改选 + 不处理撤销） */}
        {settledQuestions.length > 0 ? (
          <section aria-label="近期已处理问题卡" className="flex flex-col gap-2">
            {settledQuestions.slice(0, 5).map((q) => (
              <QuestionCard key={q.id} questionId={q.id} links={links} />
            ))}
          </section>
        ) : null}

        {/* 待答 / 提交中 / 不确定问题卡 */}
        {activeQuestions.length > 0 ? (
          <section aria-label="待处理问题卡" className="flex flex-col gap-3">
            {activeQuestions.map((q) => (
              <QuestionCard key={q.id} questionId={q.id} links={links} />
            ))}
          </section>
        ) : null}
      </div>

      {/* 底部升级聊天框：+ 附件、@/# 面板、上下文环、托管盾牌、Harness/模型温感滑块与三态运行栏 */}
      <TopicComposer
        topicId={topicId}
        topic={topic}
        projectTitle={project?.title ?? null}
        accounts={accounts}
        turns={turns}
        questions={topicQuestions}
        hasRunning={activeRunningTurns.length > 0}
        isStopping={runningIsStopping}
        runningJobId={primaryRunningJobId}
        runningStageLabel={primaryRunningTurn?.live_state?.label ?? null}
        canStop={runningCanStop}
        canStopAndRecall={Boolean(runningCanStop && runningRecallText)}
        openQuestionCount={openQuestions.length}
        sending={sendingTopics.has(topicId)}
        recallFocusSeq={recallFocusSeq}
        oldPageUrl={links?.old_page}
        onSend={handleComposerSend}
        onStop={handleStopPrimaryRunning}
        onStopAndRecall={handleStopAndRecall}
        onUploadBlob={uploadBlobFn}
        onHoldAutoAdvance={handleHoldAutoAdvance}
      />
    </div>
  );
}
