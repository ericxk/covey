/* ⌘K 快速切换（数据约定 v68）：本地秒出的部分（话题、专项、页面、记忆标题）和服务端补的部分（对话正文、超过 30 天的话题）
 * 怎么筛、怎么排、点了去哪。纯函数，组件在 QuickSwitch.tsx，单测在 scripts/quick-switch.test.mjs。
 * 说法和服务端一样（shared/search.ts）：几个词都要中；T514 只认号；纯数字号和字面都认；只中专项名的话题不一个个列（专项本身列出来）。 */
import type {
  SearchArchiveHit, SearchGroup, SearchResult, SnapshotProject, SnapshotTopic, TopicKind,
} from '@shared/api.interface';
import { searchTerms, termsHitTopic, type SearchTerm } from '@shared/search';
import { TONE_RANK, toneOf, toneWord, type ToneKey } from './lib';

export type QuickKind = 'topic' | 'project' | 'page' | 'memory' | 'turn' | 'archive' | 'all';
export interface QuickItem {
  id: string;
  kind: QuickKind;
  title: string;
  /** 第二行：专项名、命中的一段、页面说明 */
  sub: string;
  /** 右边小字：状态、几处、多久以前 */
  meta: string;
  number: number | null;
  to: string;
  tone?: ToneKey;
  /** 超过 30 天、网页上没有的话题：打开时先发 topic_fetch 取回 */
  fetch?: boolean;
}
export interface QuickSection {
  key: string;
  label: string;
  items: QuickItem[];
}

/** 每组最多几条：本地话题、专项、页面、记忆，服务端的对话正文、历史话题；空着时置顶、等你和在做、最近各几条 */
export const QUICK_MOST = { topics: 8, projects: 4, pages: 4, memory: 4, turns: 6, archive: 4, pinned: 6, live: 6, recent: 5 } as const;

/** 一个会话的地址：管家在大厅，负责人在专项页的「对话」，其余是话题页；seq 定位到那一轮 */
export function convPath(kind: TopicKind, key: string, projectKey: string | null, seq: number | null = null): string {
  const at: string = seq !== null ? `?seq=${seq}` : '';
  if (kind === 'butler') return `/butler${at}`;
  if (kind === 'lead' && projectKey) return `/projects/${encodeURIComponent(projectKey)}/chat${at}`;
  return `/topics/${encodeURIComponent(key)}${at}`;
}

/** 历史话题的地址：话题页带 fetch=1，进去先取回 */
export const archivePath = (key: string): string => `/topics/${encodeURIComponent(key)}?fetch=1`;

/** 常用页面：名字和能搜到它的词（中英文都认） */
export const PAGES: ReadonlyArray<{ title: string; to: string; words: string; sub: string }> = [
  { title: '看板', to: '/', words: '看板 首页 board home', sub: '要你处理、在做、最近交付' },
  { title: '管家', to: '/butler', words: '管家 大厅 butler hall', sub: '全员时间线、和管家说话' },
  { title: '新话题', to: '/new', words: '新话题 新建 new topic launch', sub: '直接开新话题，可选归属专项' },
  { title: '所有话题', to: '/topics', words: '话题 列表 topics', sub: '按状态筛' },
  { title: '周期任务', to: '/schedules', words: '周期任务 定时 schedule', sub: '到点起一轮' },
  { title: '设置', to: '/settings', words: '设置 配置 模型 settings config model', sub: '模型、代答、更新' },
  { title: '记忆', to: '/settings/memory', words: '记忆 规矩 资料 memory', sub: '规矩与资料' },
  { title: '工作空间', to: '/settings/workspace', words: '工作空间 主目录 常用路径 设备 仓库 workspace repo', sub: '主目录、常用路径、设备' },
  { title: '用量', to: '/settings/usage', words: '用量 token usage 花费', sub: '每天的 token' },
];

/** 专项名（负责人对话的标题写专项名） */
const projectTitle = (projects: Map<string, SnapshotProject>, key: string | null | undefined): string => (key ? projects.get(key)?.title ?? '' : '');

/** 话题自己的字段（号以外）：标题、要点、群名，小写 */
const ownHay = (t: SnapshotTopic): string =>
  `${t.title} ${t.gist?.essence ?? ''} ${t.gist?.goal ?? ''} ${t.chat?.name ?? ''}`.toLowerCase();

/** 话题算不算中：每个词都中号、标题、要点、群名或专项名，且至少一个词中在话题自己身上（同服务端） */
export function topicHit(t: SnapshotTopic, terms: readonly SearchTerm[], project: string): boolean {
  const own: string = ownHay(t);
  if (!termsHitTopic(terms, t.number, `${own} ${project.toLowerCase()}`)) return false;
  return terms.some((x: SearchTerm) => (x.number !== null && x.number === t.number) || (!x.code && own.includes(x.text)));
}

/** 排序的档：号对上 0，标题打头 1，标题里有 2，别处 3 */
function tier(t: SnapshotTopic, terms: readonly SearchTerm[]): number {
  if (terms.some((x: SearchTerm) => x.number !== null && x.number === t.number)) return 0;
  const title: string = t.title.toLowerCase();
  if (terms.some((x: SearchTerm) => !x.code && title.startsWith(x.text))) return 1;
  if (terms.some((x: SearchTerm) => !x.code && title.includes(x.text))) return 2;
  return 3;
}

const topicItem = (t: SnapshotTopic, projects: Map<string, SnapshotProject>): QuickItem => {
  const tone: ToneKey = toneOf(t);
  return {
    id: `t:${t.key}`, kind: 'topic', title: t.title, sub: projectTitle(projects, t.project_key) || t.chat?.name || '',
    meta: toneWord(tone), number: t.number, to: convPath('topic', t.key, t.project_key), tone,
  };
};

/** 本地话题：只列普通话题（管家是大厅，负责人随专项），号对上的最前，再按标题、状态（等你、在做靠前）、置顶、最近 */
export function matchTopics(topics: readonly SnapshotTopic[], projects: Map<string, SnapshotProject>, terms: readonly SearchTerm[], n: number = QUICK_MOST.topics): SnapshotTopic[] {
  if (!terms.length) return [];
  return topics
    .filter((t: SnapshotTopic) => t.kind === 'topic' && topicHit(t, terms, projectTitle(projects, t.project_key)))
    .map((t: SnapshotTopic) => ({ t, k: tier(t, terms), r: TONE_RANK[toneOf(t)] }))
    .sort((a, b) => a.k - b.k || a.r - b.r || Number(!!b.t.pinned_at) - Number(!!a.t.pinned_at) || b.t.updated_at - a.t.updated_at)
    .slice(0, n)
    .map((x) => x.t);
}

/** 本地专项：名字、目标里每个词都中（T 号不找专项） */
export function matchProjects(projects: readonly SnapshotProject[], terms: readonly SearchTerm[], n: number = QUICK_MOST.projects): SnapshotProject[] {
  if (!terms.length || terms.some((x: SearchTerm) => x.code)) return [];
  return projects
    .filter((p: SnapshotProject) => terms.every((x: SearchTerm) => `${p.title} ${p.goal}`.toLowerCase().includes(x.text)))
    .sort((a: SnapshotProject, b: SnapshotProject) => Number(b.title.toLowerCase().includes(terms[0].text)) - Number(a.title.toLowerCase().includes(terms[0].text)) || b.updated_at - a.updated_at)
    .slice(0, n);
}

/** 常用页面：名字或别名里每个词都中；hasButler 为假（管家关着）时没有大厅 */
export function matchPages(terms: readonly SearchTerm[], hasButler: boolean): typeof PAGES[number][] {
  const pages = PAGES.filter((p) => hasButler || p.to !== '/butler');
  if (!terms.length) return pages.slice(0, QUICK_MOST.pages);
  return pages.filter((p) => terms.every((x: SearchTerm) => `${p.title} ${p.words}`.toLowerCase().includes(x.text))).slice(0, QUICK_MOST.pages);
}

/** 多久以前（历史话题用，粗到天） */
export function daysAgo(at: number, now: number): string {
  const d: number = Math.floor((now - at) / 86400);
  return d >= 1 ? `${d} 天前` : '今天';
}

export interface QuickInput {
  q: string;
  topics: readonly SnapshotTopic[];
  projects: readonly SnapshotProject[];
  hasButler: boolean;
  /** 记忆标题表筛出来的（memoryCenter.ts searchTitles），已经带好地址 */
  memory: ReadonlyArray<{ code: string; title: string; to: string; kind: string }>;
  /** 服务端的结果（还没到是 null） */
  server: SearchResult | null;
  now: number;
}

/** 一屏的分组：有字时 话题 → 专项 → 页面 → 记忆 → 对话里提到 → 更早的话题 → 全部结果（T 号只在历史里时历史排最前）；
 *  没字时 置顶 → 等你和在做 → 最近 → 页面 */
export function quickSections(input: QuickInput): QuickSection[] {
  const terms: SearchTerm[] = searchTerms(input.q);
  const projects = new Map<string, SnapshotProject>(input.projects.map((p: SnapshotProject) => [p.key, p]));
  const pages: QuickSection = {
    key: 'pages', label: '页面',
    items: matchPages(terms, input.hasButler).map((p) => ({ id: `p:${p.to}`, kind: 'page' as const, title: p.title, sub: p.sub, meta: '', number: null, to: p.to })),
  };
  const own: SnapshotTopic[] = input.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  if (!terms.length) {
    const pinned: SnapshotTopic[] = own.filter((t: SnapshotTopic) => t.pinned_at).sort((a, b) => (a.pinned_at ?? 0) - (b.pinned_at ?? 0)).slice(0, QUICK_MOST.pinned);
    const taken = new Set<string>(pinned.map((t: SnapshotTopic) => t.key));
    const live: SnapshotTopic[] = own
      .filter((t: SnapshotTopic) => !taken.has(t.key) && ['waiting', 'running', 'stuck'].includes(toneOf(t)))
      .sort((a, b) => TONE_RANK[toneOf(a)] - TONE_RANK[toneOf(b)] || b.updated_at - a.updated_at)
      .slice(0, QUICK_MOST.live);
    live.forEach((t: SnapshotTopic) => taken.add(t.key));
    const recent: SnapshotTopic[] = own.filter((t: SnapshotTopic) => !taken.has(t.key)).sort((a, b) => b.updated_at - a.updated_at).slice(0, QUICK_MOST.recent);
    return [
      { key: 'pinned', label: '置顶', items: pinned.map((t) => topicItem(t, projects)) },
      { key: 'live', label: '等你和在做', items: live.map((t) => topicItem(t, projects)) },
      { key: 'recent', label: '最近', items: recent.map((t) => topicItem(t, projects)) },
      pages,
    ].filter((s: QuickSection) => s.items.length);
  }
  const local: SnapshotTopic[] = matchTopics(input.topics, projects, terms);
  const seen = new Set<string>(local.map((t: SnapshotTopic) => t.key));
  const topics: QuickSection = { key: 'topics', label: '话题', items: local.map((t) => topicItem(t, projects)) };
  const projectHits: QuickSection = {
    key: 'projects', label: '专项',
    items: matchProjects(input.projects, terms).map((p: SnapshotProject) => ({
      id: `j:${p.key}`, kind: 'project' as const, title: p.title, sub: p.goal, meta: p.counts?.topics ? `${p.counts.topics} 个话题` : '', number: null,
      to: `/projects/${encodeURIComponent(p.key)}`,
    })),
  };
  const memory: QuickSection = {
    key: 'memory', label: '记忆',
    items: input.memory.slice(0, QUICK_MOST.memory).map((m) => ({ id: `m:${m.code}`, kind: 'memory' as const, title: m.title, sub: '', meta: m.kind, number: null, to: m.to })),
  };
  const server: SearchResult | null = input.server;
  const turns: QuickSection = {
    key: 'turns', label: '对话里提到',
    items: (server?.groups ?? [])
      .filter((g: SearchGroup) => g.hits.length && !seen.has(g.topic_key))
      .slice(0, QUICK_MOST.turns)
      .map((g: SearchGroup) => ({
        id: `g:${g.topic_key}`, kind: 'turn' as const,
        title: g.kind === 'lead' ? `${projectTitle(projects, g.project_key) || '专项'} · 负责人` : g.kind === 'butler' ? '管家' : g.title,
        sub: g.hits[0].snippet, meta: g.count > 1 ? `${g.count} 处` : '', number: g.kind === 'topic' ? g.number : null,
        to: convPath(g.kind, g.topic_key, g.project_key, g.hits[0].seq),
      })),
  };
  const archive: QuickSection = {
    key: 'archive', label: '更早的话题',
    items: (server?.archived ?? []).slice(0, QUICK_MOST.archive).map((r: SearchArchiveHit) => ({
      id: `a:${r.key}`, kind: 'archive' as const, title: r.title, sub: r.project || r.essence, meta: daysAgo(r.at, input.now), number: r.number,
      to: archivePath(r.key), fetch: true,
    })),
  };
  const all: QuickSection = {
    key: 'all', label: '',
    items: [{ id: 'all', kind: 'all', title: `在搜索页看“${input.q.trim()}”的全部结果`, sub: '', meta: '', number: null, to: `/search?q=${encodeURIComponent(input.q.trim())}` }],
  };
  const numbered: boolean = terms.some((x: SearchTerm) => x.number !== null);
  const exactLocal: boolean = local.some((t: SnapshotTopic) => terms.some((x: SearchTerm) => x.number !== null && x.number === t.number));
  const exactOld: boolean = archive.items.some((i: QuickItem) => terms.some((x: SearchTerm) => x.number !== null && x.number === i.number));
  const order: QuickSection[] = numbered && !exactLocal && exactOld
    ? [archive, topics, projectHits, pages, memory, turns]
    : [topics, projectHits, pages, memory, turns, archive];
  return [...order, all].filter((s: QuickSection) => s.items.length);
}

/** 拍平成上下键走的一列 */
export const flatItems = (sections: readonly QuickSection[]): QuickItem[] => sections.flatMap((s: QuickSection) => s.items);

/** 上下键：越界绕回 */
export function moveIndex(i: number, delta: number, n: number): number {
  if (n <= 0) return 0;
  return (((i + delta) % n) + n) % n;
}
