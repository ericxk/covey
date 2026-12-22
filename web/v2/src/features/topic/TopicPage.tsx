/**
 * Covey 2.0 任务详情页（TopicPage，/topics/:id）：
 * - 按需加载话题轮次（同步写入 turns / checkpoints / questions），同代与跨代重取 bootstrap 均自动刷新；
 * - 一条任务渲染用户 + 回复双气泡；补充消息按 merged_into_job_id 标“已补充进 #N”，撤回排队走 stop { job_id }；
 * - 完整挂载直接答题问题卡（含 open / submitting / uncertain / 已结单行收敛与草稿复制）；
 * - 呈现 page_op 收件进度（已收下 → 在办 → 结果），区分 503 原号重试与 failed/expired 新号重试。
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
import { STATE_LOOK, type TopicEntity, type TurnEntity } from '@v2/shared';
import {
  useAccountIds,
  useProject,
  useTopic,
  useTopicQuestionIds,
  useTopicTone,
} from '@v2/store';
import { Badge, Button, cn, Skeleton } from '@v2/ui';
import { TopicText } from '@v2/features/links';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatClockTime, formatDurationSeconds } from '../runtime/liveStages';
import { describeTurnStatus, extractNumericJobIdFromTurn } from '../runtime/onlineDetail';
import { ProcessCard } from '../runtime/ProcessCard';
import { FailedOpsRetryBar, PageOpsBar } from '../runtime/SharedBars';
import { useEntitiesByIds, useTopicTurns } from '../runtime/storeHooks';
import { useIsStopping, useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import { TopicComposer } from './TopicComposer';

const TurnConversationBlock = React.memo(function TurnConversationBlock({
  turn,
  oldPageUrl,
  onStop,
  onWithdraw,
  onRetry,
  onLoadSteps,
  stepsLoaded,
  retryingJobId,
  withdrawingJobId,
}: {
  turn: TurnEntity;
  oldPageUrl?: string | null;
  onStop: (jobId: string, jobKey: string, seenStatus: string) => void;
  onWithdraw: (jobId: string, seenStatus: string) => void;
  onRetry: (jobId: string, seenStatus: string) => void;
  onLoadSteps: (jobKey: string) => Promise<number>;
  stepsLoaded: boolean;
  retryingJobId: string | null;
  withdrawingJobId: string | null;
}): React.ReactElement {
  const { hubClient } = useWorkspace();
  const statusInfo = describeTurnStatus(turn);
  const numericJobId = extractNumericJobIdFromTurn(turn);
  const userText = typeof turn.user_text === 'string' ? turn.user_text.trim() : '';
  const replyText = typeof turn.text === 'string' ? turn.text.trim() : '';
  const timeText = formatClockTime(turn.created_at || turn.started_at || turn.updated_at);
  const elapsedSec =
    typeof turn.finished_at === 'number' &&
    typeof turn.started_at === 'number' &&
    turn.finished_at > 0 &&
    turn.started_at > 0 &&
    turn.finished_at >= turn.started_at
      ? Math.round(turn.finished_at - turn.started_at)
      : null;

  // 1) 补充消息（merged_into_job_id != null）：不画停止态，仅画用户气泡并标“已补充进 #N”
  if (statusInfo.category === 'supplement') {
    return (
      <article
        data-turn-card={turn.job_key}
        data-turn-category="supplement"
        className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-4 py-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink-2">你</span>
            <Badge tone="neutral">{statusInfo.label}</Badge>
          </div>
          {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
        </div>
        {userText ? (
          <div className="whitespace-pre-wrap break-words text-[14px] leading-relaxed text-ink">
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
        className="flex flex-col gap-1.5 rounded-card border border-line bg-page/70 px-4 py-3 text-ink-3"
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
    const busyWithdraw = Boolean(numericJobId && withdrawingJobId === numericJobId);
    return (
      <div data-turn-card={turn.job_key} data-turn-category="queued" className="flex flex-col gap-2">
        {userText ? (
          <article className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
              <span className="font-medium text-ink-2">你</span>
              {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
            </div>
            <div className="whitespace-pre-wrap break-words text-[14px] leading-relaxed text-ink">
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
            disabled={!statusInfo.canWithdraw || !numericJobId || busyWithdraw}
            data-withdraw-job={numericJobId || ''}
            title={!numericJobId ? '等待分配任务号，暂不可撤回' : '撤回这条排队消息'}
            onClick={() => {
              if (numericJobId) onWithdraw(numericJobId, turn.status);
            }}
          >
            <Trash2 className="size-3.5" />
            <span>{busyWithdraw ? '撤回中…' : '撤回排队'}</span>
          </Button>
        </div>
      </div>
    );
  }

  // 4) 在跑 / 正在停 / 终态 / 等你 / 未知状态：用户气泡 + Covey 回复气泡双气泡呈现
  const isRunning = statusInfo.category === 'running';
  const busyRetry = Boolean(numericJobId && retryingJobId === numericJobId);

  return (
    <div
      data-turn-card={turn.job_key}
      data-turn-status={turn.status}
      className="flex flex-col gap-2"
    >
      {userText ? (
        <article className="flex flex-col gap-1.5 rounded-card border border-owner-line bg-owner-bg px-4 py-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-ink-3">
            <span className="font-medium text-ink-2">你</span>
            {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
          </div>
          <div className="whitespace-pre-wrap break-words text-[14px] leading-relaxed text-ink">
            <TopicText text={userText} hubClient={hubClient} />
          </div>
        </article>
      ) : null}

      <article className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-4 shadow-hairline">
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
                disabled={busyRetry}
                data-retry-job={numericJobId}
                onClick={() => onRetry(numericJobId, turn.status)}
              >
                <RotateCcw className={cn('size-3.5', busyRetry && 'v2-spin')} />
                <span>{busyRetry ? '重试中…' : '重试'}</span>
              </Button>
            ) : null}
            {timeText ? <span className="font-mono text-[11px] tabular-nums">{timeText}</span> : null}
          </div>
        </div>

        {isRunning ? (
          <ProcessCard
            turn={turn}
            onStop={(jid, jkey) => onStop(jid, jkey, turn.status)}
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
          <div className="whitespace-pre-wrap break-words text-[14px] leading-relaxed text-ink">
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

        {turn.model || elapsedSec !== null ? (
          <div className="v2-meta-row border-t border-line pt-2 text-[11px] text-ink-3">
            {turn.model ? <span>{turn.model}</span> : null}
            {elapsedSec !== null ? <span>用时 {formatDurationSeconds(elapsedSec)}</span> : null}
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
  const { engine } = useWorkspace();

  const cacheEpoch = useWorkspaceScope('cache:epoch');
  useWorkspaceScope(`turns:${topicId}`);
  useWorkspaceScope(`topic:${topicId}`);

  const storeTopic = useTopic(topicId);
  const topicTone = useTopicTone(topicId);
  const turns = useTopicTurns(topicId);
  const topicQuestionIds = useTopicQuestionIds(topicId);
  const topicQuestions = useEntitiesByIds('question', topicQuestionIds);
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

  const [sending, setSending] = React.useState(false);
  const [retryingJobId, setRetryingJobId] = React.useState<string | null>(null);
  const [withdrawingJobId, setWithdrawingJobId] = React.useState<string | null>(null);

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
        setTopicError(err instanceof Error ? err.message : '加载话题失败');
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

  // 打开话题或同代重取后，对正在跑的任务自动用 after_seq=0 重拉步骤（拿到旧步骤 running→done 更新）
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
      toast.error(err instanceof Error ? err.message : '加载更早轮次失败');
    } finally {
      setLoadingMore(false);
    }
  };

  const handleComposerSend = React.useCallback(
    async (text: string, delivery?: 'steer' | 'queue'): Promise<boolean> => {
      const clean = text.trim();
      if (!clean || sending || !topicId) return false;
      setSending(true);
      try {
        const hasRunning = activeRunningKeys.length > 0;
        await engine.sendMessage(topicId, clean, {
          ...(hasRunning && delivery ? { delivery } : {}),
          seenStatus: topicTone,
        });
        return true;
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '发送失败');
        return false;
      } finally {
        setSending(false);
      }
    },
    [activeRunningKeys.length, engine, sending, topicId, topicTone],
  );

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
      toast.error(err instanceof Error ? err.message : '发送停止失败');
      return false;
    }
  }, [engine, primaryRunningJobId, primaryRunningTurn, topicId]);

  const handleStopAndRecall = React.useCallback(async (): Promise<string | null> => {
    if (!primaryRunningTurn || !primaryRunningJobId) {
      toast.error('当前运行任务尚无有效任务号，暂不可停并重改');
      return null;
    }
    const recallText =
      typeof primaryRunningTurn.user_text === 'string' ? primaryRunningTurn.user_text.trim() : '';
    if (!recallText) {
      toast.info('当前运行轮没有可回填的原话');
      return null;
    }
    try {
      await engine.stopRunByJobId(topicId, primaryRunningJobId, {
        jobKey: primaryRunningTurn.job_key,
        seenStatus: primaryRunningTurn.status,
      });
      toast.success('已发起停止，并将刚发的话放回输入框');
      return recallText;
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '停并重改失败');
      return null;
    }
  }, [engine, primaryRunningJobId, primaryRunningTurn, topicId]);

  const handleStopTurn = React.useCallback(
    async (jobId: string, jobKey: string, seenStatus: string): Promise<void> => {
      try {
        await engine.stopRunByJobId(topicId, jobId, { jobKey, seenStatus });
        toast.success('停止请求已收下');
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '发送停止失败');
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
        toast.error(err instanceof Error ? err.message : '撤回排队失败');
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
        toast.error(err instanceof Error ? err.message : '发起重试失败');
      } finally {
        setRetryingJobId((cur) => (cur === jobId ? null : cur));
      }
    },
    [engine, retryingJobId, topicId],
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

  const runningCanStop = Boolean(
    primaryRunningTurn &&
      primaryRunningTurn.status === 'running' &&
      primaryRunningJobId &&
      !primaryStoppingBusy,
  );
  const runningIsStopping = Boolean(
    primaryRunningTurn &&
      (primaryRunningTurn.status === 'cancel_requested' || primaryStoppingBusy),
  );
  const runningRecallText =
    typeof primaryRunningTurn?.user_text === 'string' ? primaryRunningTurn.user_text.trim() : '';

  return (
    <div data-topic-page={topicId} className="flex min-h-full flex-col gap-4 pb-2">
      {/* 话题页头 */}
      <header className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-4 shadow-hairline">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="quiet" size="sm" onClick={() => navigate('/')}>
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
      <FailedOpsRetryBar />
      <PageOpsBar topicId={topicId} feishuUrl={links?.feishu} oldPageUrl={links?.old_page} />

      {/* 对话流（按时间先后排列） */}
      <section aria-label="任务对话" className="flex flex-col gap-3">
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
          turns.map((turn) => (
            <TurnConversationBlock
              key={turn.id}
              turn={turn}
              oldPageUrl={links?.old_page}
              onStop={(jid, jkey, st) => void handleStopTurn(jid, jkey, st)}
              onWithdraw={(jid, st) => void handleWithdrawTurn(jid, st)}
              onRetry={(jid, st) => void handleRetryTurn(jid, st)}
              onLoadSteps={handleLoadSteps}
              stepsLoaded={engine.hasLoadedTurnSteps(turn.job_key)}
              retryingJobId={retryingJobId}
              withdrawingJobId={withdrawingJobId}
            />
          ))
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

      {/* 底部升级聊天框：Harness 胶囊、模型+5 档温感滑块、三态运行栏与 390px 手机收放 */}
      <TopicComposer
        topicId={topicId}
        projectTitle={project?.title ?? null}
        accounts={accounts}
        turns={turns}
        hasRunning={activeRunningTurns.length > 0}
        isStopping={runningIsStopping}
        runningJobId={primaryRunningJobId}
        runningStageLabel={primaryRunningTurn?.live_state?.label ?? null}
        canStop={runningCanStop}
        canStopAndRecall={Boolean(runningCanStop && runningRecallText)}
        openQuestionCount={openQuestions.length}
        sending={sending}
        oldPageUrl={links?.old_page}
        onSend={handleComposerSend}
        onStop={handleStopPrimaryRunning}
        onStopAndRecall={handleStopAndRecall}
      />
    </div>
  );
}
