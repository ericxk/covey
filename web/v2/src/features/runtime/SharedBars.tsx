/**
 * 公共状态条组件：
 * - FailedOpsRetryBar：HTTP 503 / 断网等未收下操作，复用原 op_id 幂等重试；
 * - PageOpsBar：展示服务端收件进度（已收下 → 在办 → 已办完 / 未办成 / 已超时 / 结果不确定），
 *   对 failed / expired 明确生成新 op_id 重发；
 * - BridgeStatusBanner：主进程离线超 30 秒、超 10 分钟或对账降级提示。
 */
import * as React from 'react';
import { AlertTriangle, CheckCircle2, ExternalLink, Loader2, RefreshCw, RotateCcw, X } from 'lucide-react';
import { toast } from 'sonner';
import type { PageOpEntity } from '@v2/shared';
import { useBridgeMeta, useInflightOps, useStore, useTopicPageOpIds } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { describePageOp, evaluateBridgeHealth } from './onlineDetail';
import { isRetryableApiErrorCode } from './mockWorkspace';
import { useEntitiesByIds } from './storeHooks';
import { useWorkspace } from './WorkspaceContext';

/** 未收到 HTTP 202（如 503 或断网）的失败写操作重试条：严格复用原 op_id 幂等重试。 */
export function FailedOpsRetryBar(): React.ReactElement | null {
  const store = useStore();
  const { engine } = useWorkspace();
  const inflight = useInflightOps();
  const [retryingId, setRetryingId] = React.useState<string | null>(null);

  const actionableOps = React.useMemo(
    () =>
      inflight.filter(
        (op) =>
          op.status === 'retrying' ||
          (op.status === 'failed' && isRetryableApiErrorCode(op.error?.code)),
      ),
    [inflight],
  );
  if (actionableOps.length === 0) return null;

  const activeOp =
    (retryingId ? actionableOps.find((op) => op.opId === retryingId) : undefined) ??
    actionableOps.find((op) => op.status === 'retrying') ??
    actionableOps[actionableOps.length - 1];

  const isRetrying = activeOp.status === 'retrying' || retryingId === activeOp.opId;
  const failedCount = actionableOps.filter((op) => op.status === 'failed').length;

  const handleRetry = async (): Promise<void> => {
    if (isRetrying || retryingId !== null) return;
    const targetOpId = activeOp.opId;
    setRetryingId(targetOpId);
    try {
      await engine.retryFailedOp(targetOpId);
      toast.success('已按原编号重试并收下');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '重试仍未成功');
    } finally {
      setRetryingId((cur) => (cur === targetOpId ? null : cur));
    }
  };

  const handleDismiss = (): void => {
    for (const op of actionableOps) {
      if (op.status === 'failed') {
        engine.dismissFailedOp(op.opId);
      }
    }
    store.dismissFailedOps();
  };

  return (
    <div
      role="alert"
      data-failed-op-bar="true"
      className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-err-line bg-surface px-3.5 py-2 text-[12px] text-err-ink"
    >
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <AlertTriangle className="size-3.5 shrink-0" />
        <span className="min-w-0 break-words">
          {isRetrying
            ? '正在按原编号重试发送…'
            : failedCount > 1
              ? `有 ${failedCount} 项操作未送达直连服务：${activeOp.error?.message || '请检查连接后按原编号重试'}`
              : `操作未送达直连服务：${activeOp.error?.message || '请检查连接后按原编号重试'}`}
        </span>
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        <Button
          variant="secondary"
          size="sm"
          disabled={isRetrying}
          data-retry-same-op={activeOp.opId}
          onClick={() => void handleRetry()}
        >
          <RotateCcw className={cn('size-3', isRetrying && 'v2-spin')} />
          <span>{isRetrying ? '重试中…' : '按原编号重试'}</span>
        </Button>
        <Button variant="quiet" size="sm" disabled={isRetrying} onClick={handleDismiss}>
          <X className="size-3.5" />
          <span className="sr-only">关闭错误提示</span>
        </Button>
      </div>
    </div>
  );
}

/** 话题级 page_op 收件进度条：已收下 → 在办 → 结果；failed / expired 换新 op_id 重发。 */
export function PageOpsBar({
  topicId,
  feishuUrl,
  oldPageUrl,
}: {
  topicId: string;
  feishuUrl?: string | null;
  oldPageUrl?: string | null;
}): React.ReactElement | null {
  const { engine } = useWorkspace();
  const { bridge } = useBridgeMeta();
  const opIds = useTopicPageOpIds(topicId);
  const ops = useEntitiesByIds('page_op', opIds);
  const [dismissedIds, setDismissedIds] = React.useState<ReadonlySet<string>>(() => new Set());
  const [retryingOpId, setRetryingOpId] = React.useState<string | null>(null);

  const bridgeOffline = evaluateBridgeHealth(bridge).level !== 'ok';

  const visibleOps = React.useMemo(() => {
    const nowSec = Math.floor(Date.now() / 1000);
    return ops.filter((op) => {
      if (dismissedIds.has(op.id)) return false;
      if (op.state === 'done') {
        const refAt = op.finished_at ?? op.updated_at ?? op.created_at;
        // 已办完的条目仅短时展示（60 秒内或携带提示语），避免长期堆积
        return Boolean(op.message?.trim()) || nowSec - refAt <= 60;
      }
      return true;
    });
  }, [dismissedIds, ops]);

  if (visibleOps.length === 0) return null;

  const handleRetryNewOpId = async (op: PageOpEntity): Promise<void> => {
    if (retryingOpId) return;
    setRetryingOpId(op.id);
    try {
      await engine.retryServerPageOp(op);
      setDismissedIds((prev) => {
        const next = new Set(prev);
        next.add(op.id);
        return next;
      });
      toast.success('已用新编号重新提交');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '重新提交失败');
    } finally {
      setRetryingOpId((cur) => (cur === op.id ? null : cur));
    }
  };

  const handleDismiss = (id: string): void => {
    setDismissedIds((prev) => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
  };

  return (
    <div data-page-ops-bar={topicId} className="flex flex-col gap-1.5">
      {visibleOps.map((op) => {
        const view = describePageOp(op, bridgeOffline);
        const busy = retryingOpId === op.id;
        return (
          <div
            key={op.id}
            data-page-op-id={op.id}
            data-page-op-state={op.state}
            role={op.state === 'failed' || op.state === 'expired' ? 'alert' : 'status'}
            className={cn(
              'flex flex-wrap items-center justify-between gap-2 rounded-ctl border px-3 py-2 text-[12px]',
              op.state === 'failed'
                ? 'border-err-line bg-err-tint text-err-ink'
                : op.state === 'expired' || op.state === 'uncertain'
                  ? 'border-warn-line bg-warn-tint text-warn-ink'
                  : op.state === 'done'
                    ? 'border-ok-line bg-ok-tint text-ok-ink'
                    : 'border-brand-line bg-brand-tint/60 text-brand-ink',
            )}
          >
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
              {view.isActive ? (
                <Loader2 className="v2-spin size-3.5 shrink-0" />
              ) : op.state === 'done' ? (
                <CheckCircle2 className="size-3.5 shrink-0" />
              ) : (
                <AlertTriangle className="size-3.5 shrink-0" />
              )}
              <Badge tone={view.tone}>{view.stateLabel}</Badge>
              <span className="font-medium text-ink">{view.actionLabel}</span>
              {view.detail ? <span className="min-w-0 break-words text-ink-2">{view.detail}</span> : null}
            </div>

            <div className="flex shrink-0 items-center gap-1.5">
              {view.canRetryNewOpId ? (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  data-retry-new-op={op.id}
                  onClick={() => void handleRetryNewOpId(op)}
                >
                  <RotateCcw className={cn('size-3', busy && 'v2-spin')} />
                  <span>{busy ? '重发中…' : '重新发送'}</span>
                </Button>
              ) : null}
              {op.state === 'uncertain' && feishuUrl ? (
                <a
                  href={feishuUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="v2-focus inline-flex h-7 items-center gap-1 rounded-ctl border border-line-strong bg-surface px-2.5 text-[12px] font-medium text-ink no-underline hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
                >
                  <span>去飞书确认</span>
                  <ExternalLink className="size-3" />
                </a>
              ) : null}
              {op.state === 'uncertain' && !feishuUrl && oldPageUrl ? (
                <a
                  href={oldPageUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="v2-focus inline-flex h-7 items-center gap-1 rounded-ctl border border-line-strong bg-surface px-2.5 text-[12px] font-medium text-ink no-underline hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
                >
                  <span>去旧页面确认</span>
                  <ExternalLink className="size-3" />
                </a>
              ) : null}
              {!view.isActive ? (
                <Button variant="quiet" size="sm" onClick={() => handleDismiss(op.id)}>
                  <X className="size-3.5" />
                  <span className="sr-only">收起操作回执</span>
                </Button>
              ) : null}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** 全局主进程状态横幅：离线 >30s、离线 >10m 数据可能过期、或对账降级时自动提示。 */
export function BridgeStatusBanner({
  oldPageUrl,
  onManualResync,
}: {
  oldPageUrl?: string | null;
  onManualResync?: () => void;
}): React.ReactElement | null {
  const { bridge } = useBridgeMeta();
  const [nowSec, setNowSec] = React.useState(() => Math.floor(Date.now() / 1000));

  React.useEffect(() => {
    if (!bridge) return undefined;
    setNowSec(Math.floor(Date.now() / 1000));
    const timer = setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 10_000);
    return () => clearInterval(timer);
  }, [bridge]);

  const health = evaluateBridgeHealth(bridge, nowSec);
  if (health.level === 'ok' || !health.message) return null;

  return (
    <div
      role={health.level === 'stale' ? 'alert' : 'status'}
      data-bridge-banner={health.level}
      className={cn(
        'flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-[12px]',
        health.level === 'stale'
          ? 'border-err-line bg-err-tint text-err-ink'
          : 'border-warn-line bg-warn-tint text-warn-ink',
      )}
    >
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <AlertTriangle className="size-3.5 shrink-0" />
        <span className="min-w-0 break-words">{health.message}</span>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {oldPageUrl && health.level === 'stale' ? (
          <a
            href={oldPageUrl}
            target="_blank"
            rel="noreferrer"
            className="v2-focus inline-flex h-7 items-center gap-1 rounded-ctl border border-line-strong bg-surface px-2.5 text-[12px] font-medium text-ink no-underline hover:bg-hover"
          >
            <span>打开旧页面</span>
            <ExternalLink className="size-3" />
          </a>
        ) : null}
        {onManualResync ? (
          <Button variant="secondary" size="sm" onClick={onManualResync}>
            <RefreshCw className="size-3" />
            <span>刷新状态</span>
          </Button>
        ) : null}
      </div>
    </div>
  );
}
