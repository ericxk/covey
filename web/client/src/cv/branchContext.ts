/**
 * 网页「带上下文另开话题 + 结论带回原话题」的纯数据工具（单测可直接导入验证）。
 * 负责 URL 参数编解码、摘录安全裁剪、入口可见性判定与页面间临时草稿传递（不含任何底层术语）。
 */
import {
  BRANCH_EXCERPT_MAX,
  BRANCH_TOPIC_KEY_RE,
  type LaunchData,
  type SnapshotProject,
  type SnapshotTopic,
  type TopicBranchOrigin,
  type TopicKind,
  type TopicRepo,
} from '@shared/api.interface';
import { convPath } from './convPath';
import { selectProjectStatus } from './topicSelectors';

export interface BranchLaunchContext {
  from_topic: string;
  from_seq?: number;
  excerpt?: string;
}

export interface BranchSourceHint extends TopicBranchOrigin {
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

/** 来源的短标签：管家对话、负责人对话，普通话题优先 T 编号，未编号时退回「原话题」（和 Covey 的 branching.name_of 同一套叫法） */
export function branchOriginLabel(origin: Pick<TopicBranchOrigin, 'number' | 'title' | 'kind'> | null | undefined): string {
  if (origin?.kind === 'butler') return '管家对话';
  if (origin?.kind === 'lead') return '负责人对话';
  const num = origin?.number;
  return typeof num === 'number' && Number.isInteger(num) && num > 0 ? `T${num}` : '原话题';
}

/** 说明文字里怎么称呼来源：管家对话、负责人对话，普通话题一律「原话题」 */
export function branchOriginWord(origin: Pick<TopicBranchOrigin, 'number' | 'title' | 'kind'>): string {
  return origin.kind ? branchOriginLabel(origin) : '原话题';
}

/** 来源在哪一页：管家对话在大厅，负责人对话在它的专项页，普通话题在话题页 */
export function branchOriginPath(origin: Pick<TopicBranchOrigin, 'key' | 'kind' | 'project_key'>): string {
  return convPath(origin.kind ?? 'topic', origin.key, origin.project_key ?? null);
}

/** 来源是负责人对话、而它的专项已经结束或取消：那段对话只读，结论不能再并回去（和后端 branching.ended 同一条规矩） */
export function branchOriginEnded(
  origin: Pick<TopicBranchOrigin, 'key' | 'kind' | 'project_key'>,
  projects: readonly SnapshotProject[] | null | undefined,
): boolean {
  if (origin.kind !== 'lead') return false;
  const project = projects?.find((p: SnapshotProject) => p.key === origin.project_key || p.lead_topic_key === origin.key);
  const status = project ? selectProjectStatus(project) : undefined;
  return Boolean(status?.finished || status?.cancelled);
}

/** 从哪个对话另开：带给新话题页的来源提示。管家对话只有一个，负责人对话按专项名认（新话题页从快照里取），都不带标题和仓库 */
export function branchSourceOf(
  topic: Pick<SnapshotTopic, 'key' | 'number' | 'title' | 'kind' | 'project_key' | 'repos'>,
): BranchSourceHint {
  if (topic.kind !== 'topic') {
    return {
      key: topic.key,
      number: null,
      title: '',
      kind: topic.kind,
      ...(topic.kind === 'lead' && topic.project_key ? { project_key: topic.project_key } : {}),
    };
  }
  return {
    key: topic.key,
    number: topic.number ?? null,
    title: topic.title || '',
    ...(topic.repos?.length ? { repos: topic.repos } : {}),
  };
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

/** 后端收不收从这类对话另开。旧版 Covey 只有 supports_branch、没有 branch_sources，那时只收普通话题 */
export function canBranchFromKind(
  launch: Pick<LaunchData, 'supports_branch' | 'branch_sources'> | null | undefined,
  kind: TopicKind,
): boolean {
  return Boolean(launch?.supports_branch && (kind === 'topic' || launch.branch_sources?.includes(kind)));
}

/** 判断一个对话能不能作为「带上下文另开话题」的来源：私聊里没退役的普通话题，以及后端在 branch_sources 里写明的管家、负责人对话 */
export function canBranchFromTopic(
  topic: SnapshotTopic | undefined,
  launch: Pick<LaunchData, 'supports_branch' | 'branch_sources'> | null | undefined,
): boolean {
  return Boolean(
    topic
    && canBranchFromKind(launch, topic.kind)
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
