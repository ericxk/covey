import type { QueuedJobView, SayDelivery } from '@shared/api.interface';
import type { Pending } from '@client/src/lib/conv-store';

/** 网页发出的排队消息在后端对应的 message_id（与 web_ops.py PREFIX = "web-" 一致） */
export const pendingMessageId = (opId: string): string => `web-${opId}`;

/** 排队气泡的稳定 React key：有 message_id 时优先用它，保证乐观项与服务端确认项复用同一 DOM 节点、不卸载重挂 */
export const queuedJobKey = (job: Pick<QueuedJobView, 'job_id' | 'message_id'>): string =>
  job.message_id || `job:${job.job_id}`;

/** 这条乐观发送中的消息是否归属对话区底部的 QueuedBubbles（而非上方的 PendingList），两处共用同一判据保证互斥且完备 */
export const isPendingInQueueBubbles = (p: Pick<Pending, 'delivery'>, queueBubbleOn: boolean): boolean =>
  queueBubbleOn && p.delivery === 'queue';

/**
 * 判断一次发送的投递模式（`delivery`）：
 * - 新开话题或回答问题卡（有自定义 onSubmit）一律不走排队投递；
 * - 显式点击「排队」/ 按 ⌘+Enter，或当前话题运行中不支持插话（如 Antigravity，`autoQueue` 为真）时，
 *   只要后端支持排队投递（`queueSend && queueDelivery`）就直接带 `delivery: 'queue'`，
 *   让乐观消息直接落到对话区底部排队队列末尾，不会先画进上方 PendingList 抢跑到第 1 条前面。
 */
export function resolveSayDelivery(opts: {
  requested?: SayDelivery;
  autoQueue: boolean;
  queueSend: boolean;
  queueDelivery: boolean;
  fresh: boolean;
  hasCustomSubmit: boolean;
}): SayDelivery | undefined {
  if (opts.fresh || opts.hasCustomSubmit) return undefined;
  if (!opts.queueSend || !opts.queueDelivery) return undefined;
  if (opts.requested === 'queue' || opts.autoQueue) return 'queue';
  return undefined;
}

/** 历史遗留带词中下划线转义的文本在进入编辑框前顺手清理（代码块与行内代码不动） */
export function cleanQueuedEscapes(md: string): string {
  let fence = false;
  return md.split('\n').map((line: string) => {
    if (/^\s*(```|~~~)/u.test(line)) fence = !fence;
    if (fence) return line;
    return line.split(/(`[^`]*`)/u).map((part: string) => (
      part.startsWith('`') ? part : part.replace(/(?<=[\p{L}\p{N}])\\_(?=[\p{L}\p{N}])/gu, '_')
    )).join('');
  }).join('\n');
}

export type QueuedEntry =
  | { kind: 'job'; key: string; job: QueuedJobView; index: number }
  | { kind: 'pending'; key: string; pending: Pending; index: number };

/** 按严格先入先出（FIFO）合并服务端确认队列与尚未落库的乐观排队项，去重已落库的 web-<op_id> */
export function buildQueuedEntries(
  jobs: readonly QueuedJobView[],
  pending: readonly Pending[],
  queueBubbleOn: boolean,
): QueuedEntry[] {
  const confirmed = new Set<string>();
  const out: QueuedEntry[] = [];
  for (const job of jobs) {
    if (job.message_id) confirmed.add(job.message_id);
    out.push({ kind: 'job', key: queuedJobKey(job), job, index: out.length });
  }
  if (queueBubbleOn) {
    for (const p of pending) {
      if (!isPendingInQueueBubbles(p, queueBubbleOn)) continue;
      const mid: string = pendingMessageId(p.id);
      if (confirmed.has(mid)) continue;
      out.push({ kind: 'pending', key: mid, pending: p, index: out.length });
    }
  }
  return out;
}

/** 排队气泡的状态文案（乐观态与确认态保持一致，不因收到回执瞬间跳字或把第 2 条错标成下轮执行） */
export const queuedStatusLabel = (index: number, totalShown: number): string =>
  (totalShown <= 1 ? '排队中 · 下轮执行' : `排队中 · 第 ${index + 1} 条`);
