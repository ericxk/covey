/**
 * 快停、撤回、空框上键回拉、已停止空轮次瘦身与超宽单图展示的纯状态机工具。
 * 零 DOM / React 依赖，供 Composer / Conversation / chatTurn / TurnImages 与单测共用。
 */
import type { OutboxView, QueuedJobView, TurnImage, TurnView } from '@shared/api.interface';
import type { Pending, PendingFile } from '@client/src/data/pendingOps';
import { cleanQueuedEscapes } from './queuedState';

/** 单张超宽横图阈值：宽高比超过 2.4 时切换为完整 contain 展示，避免 cover 居中裁切露出大片空白 */
export const ULTRA_WIDE_IMAGE_RATIO = 2.4;

/** 双击 Esc 触发「停并重改」的最大间隔（毫秒） */
export const ESC_DOUBLE_WINDOW_MS = 650;

const REUSE_HEX_RE = /^[0-9a-f]{16,64}$/iu;
const MAX_REUSE_IMAGES = 9;

const STOPPED_TEMPLATE_RE = /^任务\s*#\d+\s*已停止[。.]?(?:(?:你撤回了这条消息，任务随之停下[。.]?)?已保存的结果和记录保留在[^。\n]+[。.]?)?(?:还有\s*\d+\s*件事在做[。.]?)?$/u;
const UNSTARTED_CANCEL_RE = /^没开工，已取消(?:（[^）\n]{1,60}）)?$/u;

export interface SingleSentImageSpec {
  wide: boolean;
  width: string;
  aspectRatio?: string;
}

/** 计算单张用户发送图片的布局规格：超宽横图完整展示不裁切，常规横图与竖图保持原比例约束 */
export function singleSentImageSpec(
  img: Pick<TurnImage, 'id' | 'w' | 'h' | 'gone'> & { src?: string },
  naturalWide = false,
): SingleSentImageSpec {
  const missing: boolean = Boolean(img.gone) || (!img.id && !img.src);
  if (missing) {
    return { wide: false, width: 'min(100%, 160px)', aspectRatio: String(4 / 3) };
  }
  const hasDim: boolean = Boolean(img.w && img.h && img.w > 0 && img.h > 0);
  const ratio: number | null = hasDim ? (img.w as number) / (img.h as number) : null;
  if (naturalWide || (ratio !== null && ratio > ULTRA_WIDE_IMAGE_RATIO)) {
    return { wide: true, width: 'min(100%, 420px)' };
  }
  const r: number = ratio ?? 4 / 3;
  return {
    wide: false,
    width: r >= 1 ? 'min(100%, 360px)' : 'min(100%, 200px)',
    aspectRatio: String(Math.min(Math.max(r, 0.75), ULTRA_WIDE_IMAGE_RATIO)),
  };
}

/** 去掉服务端为已同步图片自动拼接的尾部“附件：图片 N 张”行，还原用户原话 */
export function stripSentImageLine(text: string, images?: readonly TurnImage[]): string {
  const sentImgs: readonly TurnImage[] = (images ?? []).filter((i: TurnImage) => (i.kind ?? 'sent') === 'sent');
  const sent: number = sentImgs.length;
  if (!sent) return text;
  const activeSent: number = sentImgs.filter((i: TurnImage) => !i.gone).length;
  return text
    .replace(/\n?附件：图片 (\d+) 张(?=$|\n)/u, (line: string, n: string) => {
      const count: number = Number(n);
      return count === sent || (activeSent > 0 && count === activeSent) ? '' : line;
    })
    .trimEnd();
}

/** 判断一条已停止的助手轮次是否仅为无实质回答内容的系统模板句（可收拢为克制单行） */
export function isStoppedTemplateTurn(
  turn: Pick<TurnView, 'status' | 'body' | 'images' | 'artifacts' | 'delivery' | 'started_topics' | 'handed' | 'notes'>,
): boolean {
  if (turn.status !== 'stopped') return false;
  if (
    turn.images?.length
    || turn.artifacts?.length
    || turn.delivery
    || turn.started_topics?.length
    || turn.handed?.length
    || turn.notes?.length
  ) {
    return false;
  }
  const trimmed: string = (turn.body ?? '').trim();
  if (!trimmed) return true;
  if (trimmed.includes('\n')) return false;
  return STOPPED_TEMPLATE_RE.test(trimmed) || UNSTARTED_CANCEL_RE.test(trimmed);
}

export interface DoubleEscResult {
  action: 'ignore' | 'arm' | 'trigger';
  nextLastAt: number;
}

/** 双击 Esc 状态推进：严格门控聚焦窗格、运行中且无打开浮层/组字态 */
export function advanceDoubleEsc(
  lastAt: number,
  nowMs: number,
  gate: { paneFocused: boolean; active: boolean; blocked: boolean },
): DoubleEscResult {
  if (!gate.paneFocused || !gate.active || gate.blocked) {
    return { action: 'ignore', nextLastAt: 0 };
  }
  if (lastAt > 0 && nowMs >= lastAt && nowMs - lastAt <= ESC_DOUBLE_WINDOW_MS) {
    return { action: 'trigger', nextLastAt: 0 };
  }
  return { action: 'arm', nextLastAt: nowMs };
}

export interface RecallDraft {
  source: 'running' | 'stopped' | 'failed' | 'queued';
  text: string;
  files?: PendingFile[];
  reuseImages?: string[];
  ownerTurnKeys?: string[];
  pendingId?: string;
  jobId?: string;
  hasAttachments?: boolean;
}

type RecallTurnLike = Pick<
  TurnView,
  'key' | 'seq' | 'role' | 'status' | 'body' | 'display' | 'job_id' | 'topic_key' | 'images' | 'auto' | 'answers' | 'merged'
>;

function ownerCleanText(t: RecallTurnLike): string {
  const base: string = (t.display ?? t.body ?? '').trim();
  return cleanQueuedEscapes(stripSentImageLine(base, t.images)).trim();
}

function sentReuseIdsOf(turns: readonly RecallTurnLike[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const t of turns) {
    for (const img of t.images ?? []) {
      if ((img.kind ?? 'sent') !== 'sent' || img.gone) continue;
      const id: string = String(img.id || '').trim().toLowerCase();
      if (!REUSE_HEX_RE.test(id) || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
      if (out.length >= MAX_REUSE_IMAGES) return out;
    }
  }
  return out;
}

function sameTopic(t: RecallTurnLike, topicKey: string): boolean {
  return !t.topic_key || !topicKey || t.topic_key === topicKey;
}

function collectPrecedingOwners(turns: readonly RecallTurnLike[], beforeIdx: number, topicKey: string): RecallTurnLike[] {
  const owners: RecallTurnLike[] = [];
  for (let i = beforeIdx - 1; i >= 0; i -= 1) {
    const t: RecallTurnLike = turns[i];
    if (!sameTopic(t, topicKey)) continue;
    if (t.role === 'owner') {
      if (t.merged || t.auto || t.answers?.length) continue;
      owners.unshift(t);
      continue;
    }
    if (owners.length > 0 || t.role === 'agent') break;
  }
  return owners;
}

/** 提取指定运行中或刚停止轮次对应的用户输入（文字与未过期图片 id），供「停并重改 / 编辑重发」无损回填 */
export function extractRecallFromRound(
  turns: readonly RecallTurnLike[],
  topicKey: string,
  targetJobId?: string,
  pending?: readonly Pending[],
): RecallDraft | null {
  let agentIdx = -1;
  const wanted: string = (targetJobId ?? '').trim();
  if (wanted) {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (t.role === 'agent' && sameTopic(t, topicKey) && (t.job_id ?? '').trim() === wanted) {
        agentIdx = i;
        break;
      }
    }
  }
  if (agentIdx < 0) {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (t.role === 'agent' && sameTopic(t, topicKey) && (t.status === 'running' || t.status === 'stopped')) {
        agentIdx = i;
        break;
      }
    }
  }
  const source: 'running' | 'stopped' = agentIdx >= 0 && turns[agentIdx].status === 'stopped' ? 'stopped' : 'running';
  const owners: RecallTurnLike[] = agentIdx >= 0
    ? collectPrecedingOwners(turns, agentIdx, topicKey)
    : collectPrecedingOwners(turns, turns.length, topicKey);

  if (owners.length > 0) {
    const text: string = owners.map(ownerCleanText).filter(Boolean).join('\n\n');
    const reuseImages: string[] = sentReuseIdsOf(owners);
    const ownerTurnKeys: string[] = owners.map((o) => o.key);
    if (text || reuseImages.length) {
      return {
        source,
        text,
        ...(reuseImages.length ? { reuseImages } : {}),
        ownerTurnKeys,
      };
    }
  }

  // 刚发出不到一帧、尚未回显进 turns 时，从 pending 兜底取最新一条
  if (pending?.length) {
    for (let i = pending.length - 1; i >= 0; i -= 1) {
      const p: Pending = pending[i];
      if (p.text.trim() || p.files?.length || p.reuseImages?.length) {
        return {
          source,
          text: p.text,
          ...(p.files?.length ? { files: p.files } : {}),
          ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
          pendingId: p.id,
        };
      }
    }
  }
  return null;
}

/** 结合当前轮的 owner 列表提取单轮编辑重发草稿（用于已停止单行右侧「编辑重发」按钮） */
export function extractRecallFromOwners(owners: readonly RecallTurnLike[]): RecallDraft | null {
  const valid: RecallTurnLike[] = owners.filter((o) => o.role === 'owner' && !o.merged && !o.auto && !o.answers?.length);
  if (!valid.length) return null;
  const text: string = valid.map(ownerCleanText).filter(Boolean).join('\n\n');
  const reuseImages: string[] = sentReuseIdsOf(valid);
  if (!text && !reuseImages.length) return null;
  return {
    source: 'stopped',
    text,
    ...(reuseImages.length ? { reuseImages } : {}),
    ownerTurnKeys: valid.map((o) => o.key),
  };
}

/**
 * 空输入框按 ↑ 回拉候选解析（严格单窗格聚焦、空草稿、无候选/浮层门控）：
 * 优先级：发送失败气泡 > 最新排队消息 > 刚手动停掉轮次。
 */
export function pickUpArrowRecall(opts: {
  draft: string;
  paneFocused: boolean;
  blocked: boolean;
  pending: readonly Pending[];
  outbox: readonly Pick<OutboxView, 'op_id' | 'state'>[];
  queuedJobs: readonly QueuedJobView[];
  turns: readonly RecallTurnLike[];
  topicKey: string;
  lastStoppedJobId?: string;
}): RecallDraft | null {
  if (!opts.paneFocused || opts.blocked || opts.draft.trim().length > 0) return null;

  // 1. 最新发送失败的气泡
  const failedOps = new Set<string>(opts.outbox.filter((o) => o.state === 'failed').map((o) => o.op_id));
  for (let i = opts.pending.length - 1; i >= 0; i -= 1) {
    const p: Pending = opts.pending[i];
    if (p.phase !== 'failed' && !failedOps.has(p.id)) continue;
    if (!p.text.trim() && !p.files?.length && !p.reuseImages?.length) continue;
    return {
      source: 'failed',
      text: p.text,
      ...(p.files?.length ? { files: p.files } : {}),
      ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
      pendingId: p.id,
    };
  }

  // 2. 最新排队中消息（服务端已确认优先，其次尚未确认的乐观排队项）
  for (let i = opts.queuedJobs.length - 1; i >= 0; i -= 1) {
    const job: QueuedJobView = opts.queuedJobs[i];
    if (job.truncated) continue;
    const text: string = job.body_empty ? '' : cleanQueuedEscapes(job.text);
    const hasAttachments: boolean = Boolean(job.attachments?.length);
    if (!text.trim() && !hasAttachments) continue;
    return {
      source: 'queued',
      text,
      jobId: job.job_id,
      ...(hasAttachments ? { hasAttachments: true } : {}),
    };
  }

  // 3. 刚手动停掉的一轮（最新非事件轮次为 stopped，或显式记录了刚手动停止的 jobId）
  let latestNonEvent: RecallTurnLike | undefined;
  for (let i = opts.turns.length - 1; i >= 0; i -= 1) {
    const t = opts.turns[i];
    if (t.role === 'event' || !sameTopic(t, opts.topicKey)) continue;
    latestNonEvent = t;
    break;
  }
  const stoppedJobId: string = latestNonEvent?.role === 'agent' && latestNonEvent.status === 'stopped'
    ? (latestNonEvent.job_id ?? '').trim()
    : (opts.lastStoppedJobId ?? '').trim();
  if (stoppedJobId || (latestNonEvent?.role === 'agent' && latestNonEvent.status === 'stopped')) {
    const recalled = extractRecallFromRound(opts.turns, opts.topicKey, stoppedJobId || undefined);
    if (recalled) return { ...recalled, source: 'stopped' };
  }

  return null;
}

/** 将回填文字合入现有草稿：空草稿直接填入，已有其他草稿时前置拼接绝不静默丢字 */
export function mergeRecallIntoDraft(currentDraft: string, recalledText: string): string {
  const cur: string = currentDraft.trim();
  const next: string = recalledText.trim();
  if (!next) return currentDraft;
  if (!cur || cur === next) return next;
  return `${next}\n\n${currentDraft}`;
}
