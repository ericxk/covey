/** 手机的「话题」页（T1022）：底部标签「话题」打开的一整页，不再是侧栏抽屉滚到「最近话题」那一段（只列不在专项里的、像一层浮着的抽屉）。
 *  全部话题都在这里：先是用户钉住的「置顶」（v59，同侧栏放在要你处理上面），再是「要你处理」「在做」两组（和侧栏、看板同一口径，statusGroups.ts），再是其余话题按最近活动排，专项里的话题也在，
 *  第二行写它属于哪个专项。顶上几个筛选：全部、要你处理、在做、有结果（做完还没看）、群聊；搜索框先按标题和 T 号筛，回车去对话全文搜索。
 *  v61（UI 拍板 U36，样张 A）：群里 @ 机器人开的话题不进“其余话题”，在「群聊」一节里一个群一行（点了是 ?group= 那个群的话题）；
 *  要你处理、在做里照样有它们，第二行先写“# 群名”。
 *  纯函数，单测在 scripts/topics-list.test.mjs。 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import type { Asks } from './projectData';
import { statusGroups, type StatusRow } from './statusGroups';
import { plainPreview } from './briefOne';
import { pinnedTopics } from '@client/src/data/topicPins';
import { steadyAt } from './lib';
import { byMember, groupSub, groupTag, groupTo, sideGroups, starterWords, type SideGroup } from './groups';

export type TopicFilter = 'all' | 'act' | 'running' | 'result' | 'groups';
export const FILTERS: { key: TopicFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'act', label: '要你处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
  { key: 'groups', label: '群聊' },
];
export const BUTLER_FILTERS: { key: TopicFilter; label: string }[] = FILTERS.filter((f) => f.key !== 'groups');

/** 一行：要你处理、在做两组用 statusGroups 的行（管家、负责人、停住的专项也在里面）；其余话题是 kind topic 的行 */
export interface ListRow {
  key: string;
  to: string;
  kind: StatusRow['kind'] | 'group';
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
  key: 'pinned' | 'act' | 'running' | 'recent' | 'found' | 'groups' | 'group';
  /** key 是 group 时：哪个群（一个群一组，React 的 key 用它区分） */
  group?: string;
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

/** 其余话题一行的第二行：状态词、属于哪个专项（群里的话题是“# 群名”，同事开的再写是谁）、最新一轮的一句话（去掉 Markdown 记号，同负责人小面板的预览） */
export function recentSub(t: SnapshotTopic, projects: readonly SnapshotProject[], word: string): string {
  const p: SnapshotProject | undefined = t.project_key ? projects.find((x: SnapshotProject) => x.key === t.project_key) : undefined;
  const parts: string[] = [word, p?.title ?? '', groupTag(t), byMember(t) ? starterWords(t) : '', plainPreview(t.latest || '')].filter((x: string) => x.length > 0);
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
  group = '',
  scope = '',
): TopicsView {
  const g = statusGroups(a, snap, running);
  const allTopics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const butlerScope: boolean = scope === 'butler';
  const projectIds = new Set<string>(snap.projects.map((p: SnapshotProject) => p.key));
  const topics: SnapshotTopic[] = butlerScope
    ? allTopics.filter((t: SnapshotTopic) => (!t.project_key || !projectIds.has(t.project_key)) && !t.chat)
    : allTopics;
  const scopedKeys = new Set<string>(topics.map((t: SnapshotTopic) => t.key));
  const seen = new Map<string, SnapshotTopic>(snap.topics.map((t: SnapshotTopic) => [t.key, t]));
  const unseenOf = (key: string): boolean => !!seen.get(key)?.unseen;
  const act: ListRow[] = g.act
    .filter((r: StatusRow) => !butlerScope || scopedKeys.has(r.key))
    .map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const run: ListRow[] = g.running
    .filter((r: StatusRow) => !butlerScope || scopedKeys.has(r.key))
    .map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  const listed = new Set<string>([...act, ...run].map((r: ListRow) => r.key).concat(pins.map((t: SnapshotTopic) => t.key)));
  const recentRow = (t: SnapshotTopic): ListRow => ({
    key: t.key, to: `/topics/${encodeURIComponent(t.key)}`, kind: 'topic', tone: toneOf(t), title: t.title,
    sub: recentSub(t, snap.projects, wordOf(t)), number: t.number, at: t.updated_at, unseen: t.unseen,
  });
  const byRecent = (x: SnapshotTopic, y: SnapshotTopic): number => y.updated_at - x.updated_at || (y.number ?? 0) - (x.number ?? 0);
  // v61：群里的话题按群分（groups.ts sideGroups，要紧的群在前），不进其余话题
  const actKeys = new Set<string>(a.waiting.map((t: SnapshotTopic) => t.key));
  const stopKeys = new Set<string>([...a.stopped, ...a.stuck].map((t: SnapshotTopic) => t.key));
  const runKeys = new Set<string>(running.map((t: SnapshotTopic) => t.key));
  const chats: SideGroup[] = butlerScope
    ? []
    : sideGroups(topics, (t: SnapshotTopic) => actKeys.has(t.key), (t: SnapshotTopic) => stopKeys.has(t.key),
        (t: SnapshotTopic) => runKeys.has(t.key), steadyAt);
  const hotOf = (t: SnapshotTopic): boolean => actKeys.has(t.key) || stopKeys.has(t.key) || runKeys.has(t.key);
  const groupRow = (g: SideGroup): ListRow => ({
    key: `g:${g.key}`, to: groupTo(g.key), kind: 'group', tone: g.waiting ? 'waiting' : g.stopped ? 'stopped' : g.running ? 'running' : 'idle',
    title: g.name, sub: groupSub(g, wordOf, hotOf), number: null, at: g.steady || undefined, unseen: g.topics.some((t: SnapshotTopic) => t.unseen),
  });
  const rest: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !listed.has(t.key) && !t.chat).sort(byRecent);
  const results: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.unseen).sort(byRecent);
  const counts: Record<TopicFilter, number> = {
    all: topics.length, act: act.length, running: run.length, result: results.length, groups: butlerScope ? 0 : topics.filter((t: SnapshotTopic) => !!t.chat).length,
  };
  if (group) {  // 一个群的话题（/topics?group=）：不管筛选和搜索，按最近排
    const g: SideGroup | undefined = chats.find((x: SideGroup) => x.key === group);
    return { sections: [{ key: 'group', group, label: g?.name ?? '群聊', rows: (g?.topics ?? []).map(recentRow) }], counts };
  }
  const q: string = query.trim();
  if (q) {
    const found: ListRow[] = topics.filter((t: SnapshotTopic) => matches(t, q)).sort(byRecent).map(recentRow);
    return { sections: [{ key: 'found', label: '找到的话题', rows: found }], counts };
  }
  if (filter === 'act') return { sections: [{ key: 'act', label: '要你处理', rows: act }], counts };
  if (filter === 'running') return { sections: [{ key: 'running', label: '在做', rows: run }], counts };
  if (filter === 'result') return { sections: [{ key: 'recent', label: '有结果，还没看', rows: results.map(recentRow) }], counts };
  if (filter === 'groups') {
    return { sections: chats.map((g: SideGroup): ListSection => ({ key: 'group', group: g.key, label: g.name, rows: g.topics.map(recentRow) })), counts };
  }
  const sections: ListSection[] = [];
  if (pins.length) sections.push({ key: 'pinned', label: '置顶', rows: pins.map(recentRow) });
  if (act.length) sections.push({ key: 'act', label: '要你处理', rows: act });
  if (run.length) sections.push({ key: 'running', label: '在做', rows: run });
  if (chats.length) sections.push({ key: 'groups', label: '群聊', rows: chats.map(groupRow) });
  sections.push({ key: 'recent', label: sections.length ? '其余话题' : '全部话题', rows: rest.map(recentRow) });
  return { sections, counts };
}
