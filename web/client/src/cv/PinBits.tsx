/** 置顶的按钮和发操作：侧栏话题行悬停露出的图钉、话题页页头的图钉与手机操作面板都走这里（topicPins.ts 是纯函数）。
 *  点了通过 sendOp 先写入统一 pendingOps 薄层，侧栏和页头在视图读取前即时叠加，不管侧栏正被鼠标冻住；
 *  仅在请求未发出或 Covey 明确拒绝时回滚并说明原因；超时进入“等 Covey 确认”，不闪回原样。
 *  置顶与取消置顶均给 5 秒「撤销」，取消置顶的撤销带回原来的置顶时间，回到原来的位置。 */
import React from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { Pin } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { SNAPSHOT_KEY, newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { isOverlayPhase, overlaySnapshot, pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { INTENT_MS, PIN_LIMIT, isPinned, pinToastPlan, pinnedTopics } from '@client/src/data/topicPins';
import { AWAITING_CONFIRM_WORD } from './opWords';
import { sendOp, useTopicOverlayOps } from './sendOp';
import { holdStill } from './flip';
import { canDo } from './webOps';

const STILL_MS = 1500; // 点了以后这么久里侧栏的挪动不滑动（flip.ts holdStill）：先按点的画，回执、同步随后到，位置不变
const FULL = `最多置顶 ${PIN_LIMIT} 个话题，先取消一个`;
const DESKTOP_PINNED_DESC = '在侧栏最上面的「置顶」里';
const MOBILE_PINNED_DESC = '在列表最上面的「置顶」里';

/** 点的那一行留在鼠标底下：量下它在屏幕上的位置，等置顶区多一行或少一行画好以后（下一帧画之前），侧栏按它挪了多少滚回去。 */
function keepInPlace(row: Element | null): () => void {
  const box: HTMLElement | null = row ? (row.closest('.side-scroll') as HTMLElement | null) : null;
  if (!row || !box) return () => undefined;
  const top: number = row.getBoundingClientRect().top;
  return () => {
    window.requestAnimationFrame(() => {
      if (!row.isConnected) return;
      const moved: number = row.getBoundingClientRect().top - top;
      if (Math.abs(moved) >= 1) box.scrollTop += moved;
    });
  };
}

/** 这个部署能不能置顶：Bridge 认 topic_pin */
export function useCanPin(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_pin');
}

function latestPinOp(ops: readonly PendingOp[]): PendingOp | undefined {
  let latest: PendingOp | undefined;
  for (const op of ops) {
    if (op.intent.type === 'topic_pin' && isOverlayPhase(op.phase)) {
      if (!latest || op.createdAt >= latest.createdAt) latest = op;
    }
  }
  return latest;
}

/** 话题现在算不算置顶：先看统一 pendingOps 中生效的置顶意图，再看快照 */
export function pinnedNow(t: SnapshotTopic, ops: readonly PendingOp[] = pendingOps.topicOverlayOps(t.key)): boolean {
  const op: PendingOp | undefined = latestPinOp(ops);
  if (op && op.intent.type === 'topic_pin') return op.intent.pinned;
  return isPinned(t);
}

function pinOp(
  qc: QueryClient,
  t: SnapshotTopic,
  pinned: boolean,
  at?: number,
  row: Element | null = null,
  desktop = true,
  fromUndo = false,
): void {
  const cached: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  const effectiveSnap: SnapshotResponse | undefined = overlaySnapshot(cached, pendingOps.snapshotOps());
  if (pinned && effectiveSnap && pinnedTopics(effectiveSnap.topics).length >= PIN_LIMIT) {
    toast.error(FULL);
    return;
  }
  const curTopic: SnapshotTopic = effectiveSnap?.topics.find((x: SnapshotTopic) => x.key === t.key) ?? t;
  const was: number | undefined = curTopic.pinned_at;
  holdStill(STILL_MS);
  const keep = keepInPlace(row);
  const payload: Record<string, unknown> = pinned ? (at === undefined ? { pinned } : { pinned, at }) : { pinned };
  const promise = sendOp({ op_id: newOpId(), kind: 'topic_pin', topic_key: t.key, payload }, qc, undefined, undefined, INTENT_MS);
  keep();
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const notice = pinToastPlan({
    name,
    pinned,
    at,
    wasPinnedAt: was,
    fromUndo,
    desktop,
    desktopDescription: DESKTOP_PINNED_DESC,
    mobileDescription: MOBILE_PINNED_DESC,
  });
  if (notice) {
    const action = { label: '撤销', onClick: () => pinOp(qc, t, notice.undo.pinned, notice.undo.at, null, desktop, true) };
    if (notice.kind === 'success') {
      toast.success(notice.title, { ...(notice.description ? { description: notice.description } : {}), action, duration: notice.duration });
    } else {
      toast.message(notice.title, { action, duration: notice.duration });
    }
  }
  void promise.then((r) => {
    if (r.phase === 'done') return;
    if (r.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：置顶留在发件箱里，Covey 收到后会生效`);
    else toast.error(r.message || (pinned ? '没置顶成' : '没取消成'));
  });
}

/** 置顶、取消置顶一个话题（先按点的画，再发 topic_pin）；row 是点的那一行（侧栏里），它留在鼠标底下 */
export function usePinTopic(): (t: SnapshotTopic, pinned: boolean, row?: Element | null) => void {
  const qc: QueryClient = useQueryClient();
  const desktop: boolean = useIsDesktop();
  return (t: SnapshotTopic, pinned: boolean, row: Element | null = null) => pinOp(qc, t, pinned, undefined, row, desktop);
}

/** 图钉按钮（开关）：已置顶是强调色的实心图钉，没置顶是空心的 */
export const PinButton: React.FC<{ t: SnapshotTopic; className?: string; label?: boolean }> = ({ t, className, label }) => {
  const desktop: boolean = useIsDesktop();
  const ops: readonly PendingOp[] = useTopicOverlayOps(t.key);
  const pin = usePinTopic();
  const on: boolean = pinnedNow(t, ops);
  return (
    <button
      type="button"
      className={`${className ?? ''}${on ? ' on' : ''}`}
      aria-pressed={on}
      aria-label="置顶"
      title={on ? '已置顶，点一下取消' : desktop ? '置顶到侧栏最上面' : '置顶到列表最上面'}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        pin(t, !on, (e.currentTarget as Element).closest('.a-tpw'));
      }}
    >
      <Pin aria-hidden="true" className={on ? 'pin-on' : undefined} />
      {label ? <span>{on ? '已置顶' : '置顶'}</span> : null}
    </button>
  );
};
