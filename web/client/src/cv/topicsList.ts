/** 手机的「话题」页（T1022）：底部标签「话题」打开的一整页，不再是侧栏抽屉滚到「最近话题」那一段（只列不在专项里的、像一层浮着的抽屉）。
 *  全部话题都在这里：先是主人钉住的「置顶」（v59，同侧栏放在要你处理上面），再是「要你处理」「在做」两组（和侧栏、看板同一口径，statusGroups.ts），再是其余话题按最近活动排，专项里的话题也在，
 *  第二行写它属于哪个专项。顶上几个筛选：全部、要你处理、在做、有结果（做完还没看）；搜索框先按标题和 T 号筛，回车去对话全文搜索。
 *  纯函数，单测在 scripts/topics-list.test.mjs。 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import type { Asks } from './projectData';
import { statusGroups, type StatusRow } from './statusGroups';
import { plainPreview } from './briefOne';
import { pinnedTopics } from '@client/src/data/topicPins';

export type TopicFilter = 'all' | 'act' | 'running' | 'result';
export const FILTERS: { key: TopicFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'act', label: '要你处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
];

/** 一行：要你处理、在做两组用 statusGroups 的行（管家、负责人、停住的专项也在里面）；其余话题是 kind topic 的行 */
export interface ListRow {
  key: string;
  to: string;
  kind: StatusRow['kind'];
  /** 状态点：要你处理、在做沿用组的口径；其余话题按 listTone（调用方给） */
  tone: string;
  title: string;
  sub: string;
  number: number | null;
  avatar?: string;
  /** 右边的时间（秒）：要你处理是等了多久的起点，其余是最近活动；在做的不写 */
  at?: number;
  /** 在做的：第几步/共几步 */
  plan?: string;
  unseen: boolean;
}

export interface ListSection {
  key: 'pinned' | 'act' | 'running' | 'recent' | 'found';
  label: string;
  rows: ListRow[];
}

interface TopicsView {
  sections: ListSection[];
  counts: Record<TopicFilter, number>;
}

type Snap = Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>;

const fromStatus = (r: StatusRow, unseen: boolean): ListRow => ({
  key: r.key, to: r.to, kind: r.kind, tone: r.tone, title: r.title, sub: r.sub, number: r.number, avatar: r.avatar,
  at: r.tone === 'running' ? undefined : r.since, plan: r.plan, unseen,
});

/** T 号或标题里有这几个字（不分大小写）；“t12”“T12”“12”都算 T12 */
export function matches(t: Pick<SnapshotTopic, 'title' | 'number'>, q: string): boolean {
  const s: string = q.trim().toLowerCase();
  if (!s) return true;
  const n: string | null = /^t?(\d+)$/u.exec(s)?.[1] ?? null;
  if (n !== null && t.number !== null && String(t.number) === n) return true;
  return t.title.toLowerCase().includes(s);
}

/** 其余话题一行的第二行：状态词、属于哪个专项、最新一轮的一句话（去掉 Markdown 记号，同负责人小面板的预览） */
export function recentSub(t: SnapshotTopic, projects: readonly SnapshotProject[], word: string): string {
  const p: SnapshotProject | undefined = t.project_key ? projects.find((x: SnapshotProject) => x.key === t.project_key) : undefined;
  const parts: string[] = [word, p?.title ?? '', plainPreview(t.latest || '')].filter((x: string) => x.length > 0);
  return parts.join(' · ');
}

/**
 * 整页的分组。running 和侧栏一样由调用方给（toneOf 为 running 的普通话题）；toneOf/wordOf 给其余话题上色、写状态词（lib.ts 的 listTone、toneWord）。
 * 有搜索词时只出一组「找到的话题」：所有普通话题里标题或 T 号对得上的，按最近排。
 */
export function topicsView(
  snap: Snap,
  a: Asks,
  running: SnapshotTopic[],
  filter: TopicFilter,
  query: string,
  toneOf: (t: SnapshotTopic) => string,
  wordOf: (t: SnapshotTopic) => string,
): TopicsView {
  const g = statusGroups(a, snap, running);
  const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const seen = new Map<string, SnapshotTopic>(snap.topics.map((t: SnapshotTopic) => [t.key, t]));
  const unseenOf = (key: string): boolean => !!seen.get(key)?.unseen;
  const act: ListRow[] = g.act.map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const run: ListRow[] = g.running.map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  const listed = new Set<string>([...act, ...run].map((r: ListRow) => r.key).concat(pins.map((t: SnapshotTopic) => t.key)));
  const recentRow = (t: SnapshotTopic): ListRow => ({
    key: t.key, to: `/topics/${encodeURIComponent(t.key)}`, kind: 'topic', tone: toneOf(t), title: t.title,
    sub: recentSub(t, snap.projects, wordOf(t)), number: t.number, at: t.updated_at, unseen: t.unseen,
  });
  const byRecent = (x: SnapshotTopic, y: SnapshotTopic): number => y.updated_at - x.updated_at || (y.number ?? 0) - (x.number ?? 0);
  const rest: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !listed.has(t.key)).sort(byRecent);
  const results: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.unseen).sort(byRecent);
  const counts: Record<TopicFilter, number> = { all: topics.length, act: act.length, running: run.length, result: results.length };
  const q: string = query.trim();
  if (q) {
    const found: ListRow[] = topics.filter((t: SnapshotTopic) => matches(t, q)).sort(byRecent).map(recentRow);
    return { sections: [{ key: 'found', label: '找到的话题', rows: found }], counts };
  }
  if (filter === 'act') return { sections: [{ key: 'act', label: '要你处理', rows: act }], counts };
  if (filter === 'running') return { sections: [{ key: 'running', label: '在做', rows: run }], counts };
  if (filter === 'result') return { sections: [{ key: 'recent', label: '有结果，还没看', rows: results.map(recentRow) }], counts };
  const sections: ListSection[] = [];
  if (pins.length) sections.push({ key: 'pinned', label: '置顶', rows: pins.map(recentRow) });
  if (act.length) sections.push({ key: 'act', label: '要你处理', rows: act });
  if (run.length) sections.push({ key: 'running', label: '在做', rows: run });
  sections.push({ key: 'recent', label: sections.length ? '其余话题' : '全部话题', rows: rest.map(recentRow) });
  return { sections, counts };
}
