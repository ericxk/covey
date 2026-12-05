import type { OutboxView, QueuedJobView, SayDelivery, StopPayload, TurnView } from '@shared/api.interface';
import type { Pending } from '@client/src/lib/conv-store';

const TARGET_JOB_RE = /^[1-9]\d{0,11}$/u;
/** 认回显时容忍的跨机钟差（毫秒）：Covey 写下轮次的时钟与浏览器本机时钟可能存在偏差 */
export const ECHO_SKEW_MS = 120_000;
/** 停止回执返回 done 后若轮次仍短暂显示在跑，最多继续保持“正在停…”的毫秒数 */
export const STOP_HOLD_MS = 15_000;

/** 从轮次里找当前话题正在运行的任务号（仅认正整数；大厅/负责人对话按 topic_key 过滤） */
export function runningTargetJobId(turns: readonly Pick<TurnView, 'role' | 'status' | 'job_id' | 'topic_key'>[], topicKey: string): string {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t = turns[i];
    if (t.role !== 'agent' || t.status !== 'running') continue;
    if (t.topic_key && t.topic_key !== topicKey) continue;
    const id: string = (t.job_id ?? '').trim();
    if (TARGET_JOB_RE.test(id)) return id;
  }
  return '';
}

/** 构造发往 outbox 的停止 payload：有当前运行任务号时附带 target_job_id，防止延迟送达误停下一轮 */
export function buildStopPayload(roomLead: boolean, targetJobId: string): StopPayload {
  const id: string = targetJobId.trim();
  return {
    ...(roomLead ? { room: true } : {}),
    ...(TARGET_JOB_RE.test(id) ? { target_job_id: id } : {}),
  };
}

/** 网页发出的排队消息在后端对应的 message_id（与 web_ops.py PREFIX = "web-" 一致） */
export const pendingMessageId = (opId: string): string => `web-${opId}`;

/** 排队气泡的稳定 React key：有 message_id 时优先用它，保证乐观项与服务端确认项复用同一 DOM 节点、不卸载重挂 */
export const queuedJobKey = (job: Pick<QueuedJobView, 'job_id' | 'message_id'>): string =>
  job.message_id || `job:${job.job_id}`;

/** 这条乐观发送中的消息是否归属对话区底部的 QueuedBubbles（而非上方的 PendingList），两处共用同一判据保证互斥且完备 */
export const isPendingInQueueBubbles = (p: Pick<Pending, 'delivery'>, queueBubbleOn: boolean): boolean =>
  queueBubbleOn && p.delivery === 'queue';

/** 找到一条乐观发送消息在 turns 里对应的回显轮次（支持插话同 seq 容钟差、带附件前缀匹配与大厅 ob-<op_id> 匹配）。 */
export function findEchoedTurn<T extends Pick<TurnView, 'key' | 'role' | 'seq' | 'body' | 'started_at'>>(
  p: Pick<Pending, 'id' | 'text' | 'baseSeq' | 'at' | 'files'>,
  turns: readonly T[],
  room = false,
): T | undefined {
  const trimmed: string = p.text.trim();
  const byOwner: T | undefined = turns.find((t: T) => t.role === 'owner'
    && (t.seq > p.baseSeq || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS))
    && (p.files?.length ? t.body.trim().startsWith(trimmed) : t.body.trim() === trimmed));
  if (byOwner) return byOwner;
  if (room) return turns.find((t: T) => t.key === `ob-${p.id}`);
  return undefined;
}

/** 当前渲染帧下这条待确认消息是否已被服务端承接（已进入 turns 或 queued_jobs）。 */
export function isPendingHandedOff(
  p: Pick<Pending, 'id' | 'text' | 'baseSeq' | 'at' | 'files'>,
  turns: readonly Pick<TurnView, 'key' | 'role' | 'seq' | 'body' | 'started_at'>[],
  queuedJobs?: readonly Pick<QueuedJobView, 'message_id'>[],
  room = false,
): boolean {
  if (findEchoedTurn(p, turns, room)) return true;
  const mid: string = pendingMessageId(p.id);
  return !!queuedJobs?.some((j) => j.message_id === mid);
}

/** PendingList 在当前渲染帧实际展示的乐观气泡：与 QueuedBubbles 严格互斥，并同步隐藏已回显或已入队消息，消除 1 帧双气泡。 */
export function visiblePendingItems(
  pending: readonly Pending[],
  opts: {
    turns: readonly Pick<TurnView, 'key' | 'role' | 'seq' | 'body' | 'started_at'>[];
    queuedJobs?: readonly Pick<QueuedJobView, 'message_id'>[];
    queueBubbleOn: boolean;
    room?: boolean;
  },
): Pending[] {
  return pending.filter((p: Pending) => (
    !isPendingInQueueBubbles(p, opts.queueBubbleOn)
    && !isPendingHandedOff(p, opts.turns, opts.queuedJobs, !!opts.room)
  ));
}

/** 停止按钮是否显示“正在停…”并锁定：仅绑定发起停止时的目标任务号，轮次一停立刻解锁，换到新任务也不误锁。 */
export function computeStoppingState(opts: {
  running: boolean;
  liveJob: string;
  outbox: readonly Pick<OutboxView, 'kind' | 'state' | 'payload'>[];
  turnStopping: boolean;
  topicStopping?: boolean;
  stopOp: { id: string; posted: boolean; job: string } | null;
  stopPhase?: string;
  stopAt?: number;
  nowMs: number;
}): boolean {
  const stopPending: boolean = opts.outbox.some((o) => o.kind === 'stop' && o.state === 'new' && !o.payload?.job_id && !o.payload?.collab);
  const askedStop: boolean = opts.running && (!!opts.topicStopping || opts.turnStopping);
  const opHeld: boolean = !!opts.stopOp
    && (!opts.stopOp.job || opts.stopOp.job === opts.liveJob)
    && (!opts.stopOp.posted || opts.stopPhase === 'waiting' || (opts.stopPhase === 'done' && opts.running && opts.nowMs - (opts.stopAt ?? 0) < STOP_HOLD_MS));
  return stopPending || askedStop || opHeld;
}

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

/** 按严格先入先出（FIFO）合并服务端确认队列与尚未落库的乐观排队项，去重已落库的 web-<op_id> 及已直达 turns 的回显项 */
export function buildQueuedEntries(
  jobs: readonly QueuedJobView[],
  pending: readonly Pending[],
  queueBubbleOn: boolean,
  turns: readonly Pick<TurnView, 'key' | 'role' | 'seq' | 'body' | 'started_at'>[] = [],
  room = false,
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
      if (turns.length && findEchoedTurn(p, turns, room)) continue;
      out.push({ kind: 'pending', key: mid, pending: p, index: out.length });
    }
  }
  return out;
}

/** 排队气泡的状态文案（乐观态与确认态保持一致，不因收到回执瞬间跳字或把第 2 条错标成下轮执行） */
export const queuedStatusLabel = (index: number, totalShown: number): string =>
  (totalShown <= 1 ? '排队中 · 下轮执行' : `排队中 · 第 ${index + 1} 条`);

/** 父层持有的排队编辑会话：把草稿和稳定 React key 留在会话对象上，任务离队转入 gone 态时不卸载、不丢草稿 */
export interface QueuedEditingSession {
  jobId: string;
  entryKey: string;
  orderIndex: number;
  totalAtOpen: number;
  initialText: string;
  draft: string;
  attachments: string[];
  hasAttachments: boolean;
}

export type QueuedRenderRow =
  | { kind: 'editor'; key: string; jobId: string; liveIndex: number; gone: boolean }
  | { kind: 'card'; entry: QueuedEntry };

/** 打开一条排队消息的编辑会话，初始草稿清理历史下划线转义并绑定当前列表项的稳定 key */
export function openEditingSession(
  job: QueuedJobView,
  entryKey: string,
  index: number,
  totalShown: number,
): QueuedEditingSession {
  const initialText: string = job.body_empty ? '' : cleanQueuedEscapes(job.text);
  return {
    jobId: job.job_id,
    entryKey,
    orderIndex: index,
    totalAtOpen: totalShown,
    initialText,
    draft: initialText,
    attachments: job.attachments ?? [],
    hasAttachments: !!(job.attachments?.length),
  };
}

/** 更新编辑会话里的草稿正文，返回同一身份的新快照 */
export function updateEditingDraft(session: QueuedEditingSession | null, draft: string): QueuedEditingSession | null {
  if (!session || session.draft === draft) return session;
  return { ...session, draft };
}

/** 构造统一的排队列表渲染行：正在编辑的条目无论仍在队中还是已离队（gone），都在同一数组内复用 session.entryKey */
export function buildQueuedRenderRows(
  entries: readonly QueuedEntry[],
  editing: QueuedEditingSession | null,
  saving: boolean,
): QueuedRenderRow[] {
  const rows: QueuedRenderRow[] = [];
  let matched = false;
  for (const entry of entries) {
    if (entry.kind === 'job' && editing && entry.job.job_id === editing.jobId) {
      matched = true;
      rows.push({ kind: 'editor', key: editing.entryKey, jobId: editing.jobId, liveIndex: entry.index, gone: false });
    } else {
      rows.push({ kind: 'card', entry });
    }
  }
  if (editing && !matched) {
    const insertAt: number = Math.min(Math.max(0, editing.orderIndex), rows.length);
    rows.splice(insertAt, 0, { kind: 'editor', key: editing.entryKey, jobId: editing.jobId, liveIndex: -1, gone: !saving });
  }
  return rows;
}
