/** 置顶（v59）的按钮和发操作：侧栏话题行悬停露出的图钉、话题页页头的图钉都走这里（topicPins.ts 是纯函数）。
 *  点了先记下“点的结果”（PinIntent），侧栏和页头按它马上画，不等发件、回执和同步，也不管侧栏正被鼠标冻住（sideHold.ts）；
 *  再发 topic_pin：没办成就去掉记下的、退回原样并说原因。钉上给一句“在侧栏最上面的「置顶」里”（从下面的列表钉的时候置顶区常在视野外）；
 *  取消置顶给 5 秒「撤销」，撤销带回原来的置顶时间，回到原来的位置。
 *  网页按设置的 ops 里有没有 topic_pin 决定画不画（旧 Bridge 没有这个操作）。 */
import React, { useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { Pin } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { SNAPSHOT_KEY, newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { sendOp } from './sendOp';
import { holdStill } from './flip';
import { canDo } from './webOps';
import { INTENT_MS, PIN_LIMIT, isPinned, pinnedTopics, withPinIntents, type PinIntent } from '@client/src/data/topicPins';

const UNDO_MS = 5000;
const STILL_MS = 1500;  // 点了以后这么久里侧栏的挪动不滑动（flip.ts holdStill）：先按点的画，回执、同步随后到，位置不变

/** 点的那一行留在鼠标底下：量下它在屏幕上的位置，等置顶区多一行或少一行画好以后（下一帧画之前），侧栏按它挪了多少滚回去。
 *  侧栏已经往下滚过时浏览器自己会补（滚动锚定），量到的差是 0，什么也不做；在最上面时浏览器不补，靠这里（T1173） */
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
const PINNED_MS = 3000;
const FULL = `最多置顶 ${PIN_LIMIT} 个话题，先取消一个`;

let intents: ReadonlyMap<string, PinIntent> = new Map();
const listeners = new Set<() => void>();
function putIntent(key: string, v: PinIntent | null): void {
  const next = new Map(intents);
  if (v) next.set(key, v);
  else next.delete(key);
  intents = next;
  listeners.forEach((l: () => void) => l());
}

/** 还作数的点击（侧栏、页头叠到快照上画） */
export const usePinIntents = (): ReadonlyMap<string, PinIntent> =>
  useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => intents,
  );

/** 这个部署能不能置顶：Bridge 认 topic_pin（v59） */
export function useCanPin(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_pin');
}

/** 话题现在算不算置顶：先看还作数的点击，再看快照 */
export function pinnedNow(t: SnapshotTopic, now: ReadonlyMap<string, PinIntent> = intents): boolean {
  return isPinned(withPinIntents([t], now, Date.now())[0]);
}

function pinOp(qc: QueryClient, t: SnapshotTopic, pinned: boolean, at?: number, row: Element | null = null): void {
  const cached: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  if (pinned && cached && pinnedTopics(withPinIntents(cached.topics, intents, Date.now())).length >= PIN_LIMIT) {
    toast.error(FULL);
    return;
  }
  const was: number | undefined = withPinIntents([t], intents, Date.now())[0].pinned_at;
  const mark: PinIntent = { pinned, at: at ?? Date.now() / 1000, t: Date.now() };
  holdStill(STILL_MS);
  const keep = keepInPlace(row);
  putIntent(t.key, mark);
  keep();
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  if (!pinned && typeof was === 'number') {
    toast.message(`已取消置顶：${name}`, { action: { label: '撤销', onClick: () => pinOp(qc, t, true, was) }, duration: UNDO_MS });
  } else if (pinned && at === undefined) {
    toast.success(`已置顶：${name}`, { description: '在侧栏最上面的「置顶」里', duration: PINNED_MS });
  }
  const payload: Record<string, unknown> = pinned ? (at === undefined ? { pinned } : { pinned, at }) : { pinned };
  void sendOp({ op_id: newOpId(), kind: 'topic_pin', topic_key: t.key, payload }, qc, undefined, undefined, INTENT_MS).then((r) => {
    if (r.phase === 'done') return;
    if (intents.get(t.key) === mark) putIntent(t.key, null);
    if (r.phase === 'timeout') toast.message('置顶还在发件箱里，Covey 收到后会改');
    else toast.error(r.message || (pinned ? '没置顶成' : '没取消成'));
  });
}

/** 置顶、取消置顶一个话题（先按点的画，再发 topic_pin）；row 是点的那一行（侧栏里），它留在鼠标底下 */
export function usePinTopic(): (t: SnapshotTopic, pinned: boolean, row?: Element | null) => void {
  const qc: QueryClient = useQueryClient();
  return (t: SnapshotTopic, pinned: boolean, row: Element | null = null) => pinOp(qc, t, pinned, undefined, row);
}

/** 图钉按钮（开关）：已置顶是强调色的实心图钉，没置顶是空心的；不用划掉的图钉（T1173 主人反馈：钉上以后行尾露出划掉的图钉，
 *  看着像“没钉”，看不出哪些钉了）。label：页头那种带字的，写“已置顶”或“置顶”。className 给位置（侧栏行尾 a-pinb、页头 btn sm） */
export const PinButton: React.FC<{ t: SnapshotTopic; className?: string; label?: boolean }> = ({ t, className, label }) => {
  usePinIntents();
  const pin = usePinTopic();
  const on: boolean = pinnedNow(t);
  return (
    <button
      type="button"
      className={`${className ?? ''}${on ? ' on' : ''}`}
      aria-pressed={on}
      aria-label="置顶"
      title={on ? '已置顶，点一下取消' : '置顶到侧栏最上面'}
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
