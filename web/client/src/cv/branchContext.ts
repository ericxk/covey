/**
 * 网页「带上下文另开话题 + 结论带回原话题」的纯数据工具（单测可直接导入验证）。
 * 负责 URL 参数编解码、摘录安全裁剪、入口可见性判定与页面间临时草稿传递（不含任何底层术语）。
 */
import { BRANCH_EXCERPT_MAX, BRANCH_TOPIC_KEY_RE, type SnapshotTopic, type TopicBranchOrigin, type TopicRepo } from '@shared/api.interface';

export interface BranchLaunchContext {
  from_topic: string;
  from_seq?: number;
  excerpt?: string;
}

export interface BranchSourceHint {
  key: string;
  number: number | null;
  title: string;
  repos?: TopicRepo[];
}

export interface BranchDraft {
  from_topic: string;
  from_seq?: number;
  excerpt?: string;
  source?: BranchSourceHint;
}

export interface ParsedBranchParams {
  fromTopic: string;
  fromSeq: number | null;
  projectKey: string;
}

const DRAFT_STORAGE_PREFIX = 'covey.branchDraft.v1:';
const memoryDrafts = new Map<string, BranchDraft>();

/** 按码点裁剪摘录到协议上限，超出时显式补省略号 */
export function clipBranchExcerpt(raw: string | null | undefined, maxChars: number = BRANCH_EXCERPT_MAX): string {
  const clean: string = String(raw ?? '').replace(/\0/gu, '').trim();
  if (!clean) return '';
  const chars: string[] = Array.from(clean);
  if (chars.length <= maxChars) return clean;
  return maxChars > 1 ? `${chars.slice(0, maxChars - 1).join('').trimEnd()}…` : '…';
}

/** 构造「带上下文另开话题」跳转地址（/new?from=...&seq=...&project=...） */
export function buildBranchNewPath(opts: {
  topicKey: string;
  seq?: number | null;
  projectKey?: string | null;
}): string {
  const params = new URLSearchParams();
  const key: string = opts.topicKey.trim();
  if (key) params.set('from', key);
  if (typeof opts.seq === 'number' && Number.isInteger(opts.seq) && opts.seq >= 1 && opts.seq <= 1_000_000) {
    params.set('seq', String(opts.seq));
  }
  const project: string = String(opts.projectKey ?? '').trim();
  if (project) params.set('project', project);
  const qs: string = params.toString();
  return qs ? `/new?${qs}` : '/new';
}

/** 从 /new 的 query 字符串解析来源话题、锚点轮次与归属分组/专项（不接受 URL 传入 excerpt，避免隐藏提示词注入） */
export function parseBranchParams(search: string): ParsedBranchParams {
  const params = new URLSearchParams(search);
  const rawFrom: string = (params.get('from') ?? '').trim();
  const fromTopic: string = BRANCH_TOPIC_KEY_RE.test(rawFrom) ? rawFrom : '';
  const rawSeq: string = (params.get('seq') ?? '').trim();
  let fromSeq: number | null = null;
  if (fromTopic && /^[1-9]\d{0,6}$/u.test(rawSeq)) {
    const n = Number(rawSeq);
    if (Number.isInteger(n) && n >= 1 && n <= 1_000_000) fromSeq = n;
  }
  const projectKey: string = (params.get('project') ?? '').trim();
  return { fromTopic, fromSeq, projectKey };
}

/** 原话题短标签：优先 T 编号，未编号时退回「原话题」 */
export function branchOriginLabel(origin: Pick<TopicBranchOrigin, 'number' | 'title'> | null | undefined): string {
  const num = origin?.number;
  return typeof num === 'number' && Number.isInteger(num) && num > 0 ? `T${num}` : '原话题';
}

/** 判断 launchOnly 发射态输入框是否允许提交（显式尊重 canSubmit === false，用于旧版后端不支持支线时阻断发送与回车） */
export function canLaunchSubmit(opts: {
  text: string;
  sending: boolean;
  attachmentsReady: boolean;
  canSubmit?: boolean;
}): boolean {
  return opts.canSubmit !== false && Boolean(opts.text.trim()) && !opts.sending && opts.attachmentsReady;
}

/** 判断话题是否允许作为「带上下文另开话题」的来源（仅私聊非退役普通话题且后端声明 supports_branch） */
export function canBranchFromTopic(topic: SnapshotTopic | undefined, supportsBranch: boolean): boolean {
  return Boolean(
    supportsBranch
    && topic
    && topic.kind === 'topic'
    && !topic.chat
    && !topic.outside
    && !topic.caps?.readonly_reason,
  );
}

function draftKey(fromTopic: string, fromSeq: number | null): string {
  return `${DRAFT_STORAGE_PREFIX}${fromTopic}:${fromSeq ?? 0}`;
}

/** 暂存点击「另开话题聊」时带出的摘录与来源提示，避免超长正文塞进 URL 并支持刷新保留 */
export function saveBranchDraft(draft: BranchDraft): void {
  const key = draftKey(draft.from_topic, draft.from_seq ?? null);
  const clean: BranchDraft = {
    from_topic: draft.from_topic,
    ...(typeof draft.from_seq === 'number' && draft.from_seq >= 1 ? { from_seq: draft.from_seq } : {}),
    ...(draft.excerpt ? { excerpt: clipBranchExcerpt(draft.excerpt) } : {}),
    ...(draft.source ? { source: draft.source } : {}),
  };
  memoryDrafts.set(key, clean);
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(key, JSON.stringify(clean));
    }
  } catch {
    // 隐私模式或禁用 storage 时退回内存缓存
  }
}

export function readBranchDraft(fromTopic: string, fromSeq: number | null): BranchDraft | null {
  if (!fromTopic) return null;
  const key = draftKey(fromTopic, fromSeq);
  const hit = memoryDrafts.get(key);
  if (hit) return hit;
  try {
    if (typeof sessionStorage !== 'undefined') {
      const raw = sessionStorage.getItem(key);
      if (raw) {
        const parsed = JSON.parse(raw) as BranchDraft;
        if (parsed && parsed.from_topic === fromTopic) {
          memoryDrafts.set(key, parsed);
          return parsed;
        }
      }
    }
  } catch {
    // 忽略损坏的会话缓存
  }
  return null;
}

export function clearBranchDraft(fromTopic: string, fromSeq: number | null): void {
  if (!fromTopic) return;
  const key = draftKey(fromTopic, fromSeq);
  memoryDrafts.delete(key);
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem(key);
    }
  } catch {
    // 忽略存储清理异常
  }
}
