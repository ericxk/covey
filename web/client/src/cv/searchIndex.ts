/**
 * 随快照增量复用的预建搜索索引（供 ⌘K 快切、搜索页与侧栏筛选统一共用）：
 * - 条目级 WeakMap<SnapshotTopic, OwnTextCache>：增量快照未变的话题零字符串拼接、零重复小写化；
 *   覆盖标题、topic_gist 全字段（essence/goal/involves/changed/related）、群名、仓库名/分支、提交号、交付状态与产物文件名；
 * - 统一调用 shared/search.ts 的 topicFieldMatch 与结构化筛选函数，消除三处入口的拆词、字段与容错割裂；
 * - 快照级索引按 (topics, projects, qKeys) 缓存：一次建好 byKey、byNumber、butlerEntry、leadEntries 与默认态预排序列表。
 */
import type {
  MemoryIndex,
  MemoryKind,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import {
  compactSearchText,
  fastTopicTier,
  matchesDeskState,
  matchesSearchLayer,
  matchesSearchStatus,
  matchesSearchTime,
  normalizeSearchFilters,
  searchTerms,
  termMatchQuality,
  timeRangeCutoff,
  topicFieldMatch,
  type NormalizedSearchFilters,
  type SearchFilters,
  type SearchTerm,
  type TopicMatchOutcome,
} from '@shared/search';
import { byNumberDesc } from './lib';
import { titleScope, type TitleHit } from './memoryCenter';
import {
  compareRunningTopics,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectTopicActivityAt,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import type { ToneKey } from './look.gen';

export interface IndexedTopic {
  topic: SnapshotTopic;
  key: string;
  kind: SnapshotTopic['kind'];
  number: number | null;
  projectKey: string | null;
  isChat: boolean;
  titleLower: string;
  gistLower: string;
  chatLower: string;
  repoLower: string;
  commitsLower: string;
  deliveryLower: string;
  artifactLower: string;
  /** 话题自己的小写拼接串：title + gist + chat + repos + commits + delivery + artifacts */
  ownLower: string;
  ownCompact: string;
  projectTitle: string;
  projectLower: string;
  projectCompact: string;
  /** ownLower + ' ' + projectLower */
  fullLower: string;
  updatedAt: number;
  /** 稳定活跃时刻（运行中话题脱离随心跳刷新的 updated_at） */
  activityAt: number;
  pinnedAt: number;
  tone: ToneKey;
  word: string;
  live: boolean;
  inFlight: boolean;
  sortKey: number;
  deskState: string | undefined;
}

export interface IndexedProject {
  project: SnapshotProject;
  key: string;
  keyLower: string;
  titleLower: string;
  hayLower: string;
  hayCompact: string;
  closed: boolean;
  updatedAt: number;
  steadyAt: number;
}

export interface SnapshotSearchIndex {
  topics: readonly IndexedTopic[];
  byKey: ReadonlyMap<string, IndexedTopic>;
  byNumber: ReadonlyMap<number, IndexedTopic>;
  /** 管家会话索引项（供 layer='butler' 筛选直接命中） */
  butlerEntry: IndexedTopic | null;
  /** 专项负责人会话索引项（供 layer='project' 筛选直接命中） */
  leadEntries: readonly IndexedTopic[];
  chatKeys: ReadonlySet<string>;
  projectMap: ReadonlyMap<string, SnapshotProject>;
  projectIds: ReadonlySet<string>;
  /** 带负责人的专项 key 集合（不含 mode='group' 的轻分组），用于快照内 layer='topic'/'project_topic' 区分 */
  managedProjectIds: ReadonlySet<string>;
  /** 轻分组 key 集合（mode='group'），用于目录/归档话题保留历史专项归属的同时把轻分组归入普通话题 */
  groupProjectIds: ReadonlySet<string>;
  projects: readonly IndexedProject[];
  /** 已按 pinned_at 排好序的置顶普通话题 */
  pinned: readonly IndexedTopic[];
  /** 已按 sortKey + updatedAt 排好序的活跃普通话题（非置顶） */
  live: readonly IndexedTopic[];
  /** 线性 Top-K 选出的最近非置顶/非活跃普通话题（避免空态全量排序） */
  recentTop: readonly IndexedTopic[];
  /** 全部话题（含管家、负责人）按 key 的 O(1) 映射 */
  allTopicsByKey: ReadonlyMap<string, SnapshotTopic>;
}

interface OwnTextCache {
  titleLower: string;
  gistLower: string;
  chatLower: string;
  repoLower: string;
  commitsLower: string;
  deliveryLower: string;
  artifactLower: string;
  ownLower: string;
  ownCompact: string;
}

const ownTextCache = new WeakMap<SnapshotTopic, OwnTextCache>();

function getOwnText(t: SnapshotTopic): OwnTextCache {
  let cached: OwnTextCache | undefined = ownTextCache.get(t);
  if (cached) return cached;
  const titleLower: string = (t.title ?? '').toLowerCase();
  const gistParts: string[] = [];
  const pushGist = (v: unknown): void => {
    if (typeof v === 'string' && v) gistParts.push(v);
    else if (Array.isArray(v) && v.length) gistParts.push(v.map(String).join(' '));
  };
  pushGist(t.gist?.essence);
  pushGist(t.gist?.goal);
  pushGist(t.gist?.involves);
  pushGist(t.gist?.changed);
  pushGist(t.gist?.related);
  const gistLower: string = gistParts.length ? gistParts.join(' ').toLowerCase() : '';
  const chatLower: string = t.chat?.name ? t.chat.name.toLowerCase() : '';

  const repoParts: string[] = [];
  if (t.workspace) repoParts.push(t.workspace);
  if (t.search_repos?.length) repoParts.push(...t.search_repos);
  if (t.repos?.length) {
    for (let i = 0; i < t.repos.length; i += 1) {
      const r = t.repos[i];
      if (r.name) repoParts.push(r.name);
      if (r.branch) repoParts.push(r.branch);
      if (r.worktree_tail) repoParts.push(r.worktree_tail);
    }
  }
  const repoLower: string = repoParts.length ? repoParts.join(' ').toLowerCase() : '';

  const commitParts: string[] = [];
  if (t.delivery_state?.commits?.length) commitParts.push(...t.delivery_state.commits);
  if (t.search_commits?.length) commitParts.push(...t.search_commits);
  const commitsLower: string = commitParts.length ? commitParts.join(' ').toLowerCase() : '';

  const deliveryParts: string[] = [];
  if (t.delivery_state) {
    if (t.delivery_state.label) deliveryParts.push(t.delivery_state.label);
    if (t.delivery_state.layer) deliveryParts.push(t.delivery_state.layer);
    if (t.delivery_state.stage) deliveryParts.push(t.delivery_state.stage);
    if (t.delivery_state.phase) deliveryParts.push(t.delivery_state.phase);
    if (t.delivery_state.detail) deliveryParts.push(t.delivery_state.detail);
  }
  const deliveryLower: string = deliveryParts.length ? deliveryParts.join(' ').toLowerCase() : '';
  const artifactLower: string = t.search_artifacts?.length ? t.search_artifacts.join(' ').toLowerCase() : '';

  const extra: string[] = [gistLower, chatLower, repoLower, commitsLower, deliveryLower, artifactLower].filter(Boolean);
  const ownLower: string = extra.length ? `${titleLower} ${extra.join(' ')}` : titleLower;
  const ownCompact: string = compactSearchText(ownLower);
  cached = { titleLower, gistLower, chatLower, repoLower, commitsLower, deliveryLower, artifactLower, ownLower, ownCompact };
  ownTextCache.set(t, cached);
  return cached;
}

interface CachedProjectText {
  keyLower: string;
  titleLower: string;
  hayLower: string;
  hayCompact: string;
  closed: boolean;
}

const projectTextCache = new WeakMap<SnapshotProject, CachedProjectText>();

function getProjectText(p: SnapshotProject): CachedProjectText {
  let cached: CachedProjectText | undefined = projectTextCache.get(p);
  if (cached) return cached;
  const keyLower: string = p.key.toLowerCase();
  const titleLower: string = p.title.toLowerCase();
  const goalLower: string = p.goal ? p.goal.toLowerCase() : '';
  const hayLower: string = goalLower ? `${titleLower} ${goalLower}` : titleLower;
  const hayCompact: string = compactSearchText(hayLower);
  cached = { keyLower, titleLower, hayLower, hayCompact, closed: selectProjectStatus(p).closed };
  projectTextCache.set(p, cached);
  return cached;
}

/** 线性 Top-K 选择：从数组中取稳定活跃时刻 activityAt 最大的前 k 项，O(N * k)，k ≤ 16 时远快于全量 O(N log N) 排序 */
export function pickTopRecent(
  items: readonly IndexedTopic[],
  k: number,
  skip?: ReadonlySet<string>,
  predicate?: (entry: IndexedTopic) => boolean,
): IndexedTopic[] {
  if (k <= 0) return [];
  const before = (a: IndexedTopic, b: IndexedTopic): boolean => (
    a.activityAt !== b.activityAt ? a.activityAt > b.activityAt : byNumberDesc(a.topic, b.topic) < 0
  );
  const top: IndexedTopic[] = [];
  for (let i = 0; i < items.length; i += 1) {
    const it: IndexedTopic = items[i];
    if (skip?.has(it.key)) continue;
    if (predicate && !predicate(it)) continue;
    if (top.length < k) {
      let pos: number = top.length;
      while (pos > 0 && before(it, top[pos - 1])) pos -= 1;
      top.splice(pos, 0, it);
    } else if (before(it, top[k - 1])) {
      let pos: number = k - 1;
      while (pos > 0 && before(it, top[pos - 1])) pos -= 1;
      top.splice(pos, 0, it);
      top.length = k;
    }
  }
  return top;
}

function makeIndexedTopic(
  t: SnapshotTopic,
  projectTitle: string,
  projectLower: string,
  viewOpts: { qKeys?: ReadonlySet<string>; now?: number },
): IndexedTopic {
  const own: OwnTextCache = getOwnText(t);
  const fullLower: string = projectLower ? `${own.ownLower} ${projectLower}` : own.ownLower;
  const projectCompact: string = projectLower ? compactSearchText(projectLower) : '';
  const v: SelectedTopicView = selectTopicView(t, viewOpts);
  return {
    topic: t,
    key: t.key,
    kind: t.kind,
    number: t.number,
    projectKey: t.project_key,
    isChat: Boolean(t.chat),
    titleLower: own.titleLower,
    gistLower: own.gistLower,
    chatLower: own.chatLower,
    repoLower: own.repoLower,
    commitsLower: own.commitsLower,
    deliveryLower: own.deliveryLower,
    artifactLower: own.artifactLower,
    ownLower: own.ownLower,
    ownCompact: own.ownCompact,
    projectTitle,
    projectLower,
    projectCompact,
    fullLower,
    updatedAt: t.updated_at,
    activityAt: selectTopicActivityAt(t, viewOpts),
    pinnedAt: t.pinned_at ?? 0,
    tone: v.tone,
    word: v.word,
    live: v.live,
    inFlight: v.doing || v.stuck,
    sortKey: v.sortKey,
    deskState: t.desk_state,
  };
}

/** 构建一份完整搜索索引（内部复用条目级 WeakMap，单条变更仅重算变更条目） */
export function buildSearchIndex(
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
  qKeys?: ReadonlySet<string>,
  now?: number,
): SnapshotSearchIndex {
  const projectMap = new Map<string, SnapshotProject>();
  const projectIds = new Set<string>();
  const managedProjectIds = new Set<string>();
  const groupProjectIds = new Set<string>();
  const indexedProjects: IndexedProject[] = [];
  const projectLowerMap = new Map<string, { title: string; lower: string }>();
  const ownByProject = new Map<string, SnapshotTopic[]>();
  const leadByProject = new Map<string, SnapshotTopic>();
  const leadByKey = new Map<string, SnapshotTopic>();

  for (let i = 0; i < projects.length; i += 1) {
    const p: SnapshotProject = projects[i];
    projectMap.set(p.key, p);
    projectIds.add(p.key);
    if (p.mode === 'group') groupProjectIds.add(p.key);
    else managedProjectIds.add(p.key);
    const pt: CachedProjectText = getProjectText(p);
    projectLowerMap.set(p.key, { title: p.title, lower: pt.titleLower });
  }

  const indexedTopics: IndexedTopic[] = [];
  const byKey = new Map<string, IndexedTopic>();
  const byNumber = new Map<number, IndexedTopic>();
  const chatKeys = new Set<string>();
  const allTopicsByKey = new Map<string, SnapshotTopic>();
  const pinned: IndexedTopic[] = [];
  const liveRaw: IndexedTopic[] = [];
  const leadEntries: IndexedTopic[] = [];
  let butlerEntry: IndexedTopic | null = null;
  const viewOpts = { qKeys, now };

  for (let i = 0; i < topics.length; i += 1) {
    const t: SnapshotTopic = topics[i];
    allTopicsByKey.set(t.key, t);
    if (t.chat) chatKeys.add(t.key);
    if (t.kind === 'butler') {
      if (!butlerEntry) butlerEntry = makeIndexedTopic(t, '', '', viewOpts);
      continue;
    }
    if (t.kind === 'lead') {
      leadByKey.set(t.key, t);
      if (t.project_key && !leadByProject.has(t.project_key)) leadByProject.set(t.project_key, t);
      if (t.project_key && !managedProjectIds.has(t.project_key)) continue;
      const pMeta = t.project_key ? projectLowerMap.get(t.project_key) : undefined;
      leadEntries.push(makeIndexedTopic(t, pMeta?.title ?? '', pMeta?.lower ?? '', viewOpts));
      continue;
    }
    if (t.kind !== 'topic') continue;
    if (t.project_key) {
      let bucket: SnapshotTopic[] | undefined = ownByProject.get(t.project_key);
      if (!bucket) {
        bucket = [];
        ownByProject.set(t.project_key, bucket);
      }
      bucket.push(t);
    }

    const pMeta = t.project_key ? projectLowerMap.get(t.project_key) : undefined;
    const entry: IndexedTopic = makeIndexedTopic(t, pMeta?.title ?? '', pMeta?.lower ?? '', viewOpts);
    indexedTopics.push(entry);
    byKey.set(t.key, entry);
    if (t.number !== null && !byNumber.has(t.number)) byNumber.set(t.number, entry);
    if (entry.pinnedAt > 0) pinned.push(entry);
    else if (entry.live) liveRaw.push(entry);
  }

  for (let i = 0; i < projects.length; i += 1) {
    const p: SnapshotProject = projects[i];
    const pt: CachedProjectText = getProjectText(p);
    const lead: SnapshotTopic | undefined = (p.lead_topic_key ? leadByKey.get(p.lead_topic_key) : undefined)
      ?? leadByProject.get(p.key);
    const own: SnapshotTopic[] = ownByProject.get(p.key) ?? [];
    indexedProjects.push({
      project: p,
      key: p.key,
      keyLower: pt.keyLower,
      titleLower: pt.titleLower,
      hayLower: pt.hayLower,
      hayCompact: pt.hayCompact,
      closed: pt.closed,
      updatedAt: p.updated_at,
      steadyAt: selectProjectSteadyAt(p, lead, own, viewOpts),
    });
  }
  indexedProjects.sort((a: IndexedProject, b: IndexedProject) =>
    Number(a.closed) - Number(b.closed) || b.steadyAt - a.steadyAt || a.key.localeCompare(b.key),
  );

  pinned.sort((a: IndexedTopic, b: IndexedTopic) => a.pinnedAt - b.pinnedAt || a.key.localeCompare(b.key));
  liveRaw.sort((a: IndexedTopic, b: IndexedTopic) => {
    if (a.sortKey !== b.sortKey) return a.sortKey - b.sortKey;
    if (a.inFlight && b.inFlight) return compareRunningTopics(a.topic, b.topic);
    return b.activityAt - a.activityAt || byNumberDesc(a.topic, b.topic);
  });

  const taken = new Set<string>();
  for (let i = 0; i < pinned.length && i < 6; i += 1) taken.add(pinned[i].key);
  for (let i = 0; i < liveRaw.length && i < 6; i += 1) taken.add(liveRaw[i].key);
  const recentTop: IndexedTopic[] = pickTopRecent(indexedTopics, 12, taken);

  return {
    topics: indexedTopics,
    byKey,
    byNumber,
    butlerEntry,
    leadEntries,
    chatKeys,
    projectMap,
    projectIds,
    managedProjectIds,
    groupProjectIds,
    projects: indexedProjects,
    pinned,
    live: liveRaw,
    recentTop,
    allTopicsByKey,
  };
}

interface SnapshotCacheSlot {
  projects: readonly SnapshotProject[];
  qKeySig: string;
  index: SnapshotSearchIndex;
}

const snapshotIndexCache = new WeakMap<readonly SnapshotTopic[], SnapshotCacheSlot>();

/** 按 (topics, projects, openQuestionKeys) 缓存并复用预建搜索索引 */
export function getSearchIndex(
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
  qKeys?: ReadonlySet<string>,
  now?: number,
): SnapshotSearchIndex {
  const qKeySig: string = qKeys && qKeys.size > 0 ? [...qKeys].sort().join(',') : '';
  const hit: SnapshotCacheSlot | undefined = snapshotIndexCache.get(topics);
  if (hit && hit.projects === projects && hit.qKeySig === qKeySig) {
    return hit.index;
  }
  const index: SnapshotSearchIndex = buildSearchIndex(topics, projects, qKeys, now);
  snapshotIndexCache.set(topics, { projects, qKeySig, index });
  return index;
}

/** 统一字段匹配与打分（覆盖标题、topic_gist、群名、仓库、提交号、交付状态、产物与容错） */
export function indexedTopicMatch(entry: IndexedTopic, terms: readonly SearchTerm[]): TopicMatchOutcome {
  return topicFieldMatch(terms, entry.number, {
    titleLower: entry.titleLower,
    gistLower: entry.gistLower,
    projectLower: entry.projectLower,
    chatLower: entry.chatLower,
    repoLower: entry.repoLower,
    commitsLower: entry.commitsLower,
    deliveryLower: entry.deliveryLower,
    artifactLower: entry.artifactLower,
    ownLower: entry.ownLower,
    ownCompact: entry.ownCompact,
    projectCompact: entry.projectCompact,
  });
}

/** 命中判定（统一复用 topicFieldMatch） */
export function indexedTopicHits(entry: IndexedTopic, terms: readonly SearchTerm[]): boolean {
  return indexedTopicMatch(entry, terms).matched;
}

/** 命中分档：0 号精确，1 标题打头精确，2 标题命中精确，3 其余字段精确，4 紧缩/提交号前缀，5 容错模糊 */
export function indexedTopicTier(entry: IndexedTopic, terms: readonly SearchTerm[]): number {
  return indexedTopicMatch(entry, terms).tier;
}

export function indexedTopicInScope(
  entry: IndexedTopic,
  scope: string,
  projectIds: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') {
    if (entry.kind === 'butler') return true;
    return entry.kind === 'topic' && (!entry.projectKey || !projectIds.has(entry.projectKey)) && !entry.isChat;
  }
  return entry.projectKey === scope;
}

export function indexedTopicMatchesFilters(
  entry: IndexedTopic,
  filters: NormalizedSearchFilters,
  projectIds: ReadonlySet<string>,
  nowSec: number,
  groupProjectIds?: ReadonlySet<string>,
): boolean {
  if (!indexedTopicInScope(entry, filters.scope, projectIds)) return false;
  if (!matchesSearchLayer(entry.kind, entry.projectKey, filters.layer, groupProjectIds)) return false;
  if (!matchesSearchStatus(entry.tone, filters.status)) return false;
  const cutoff: number = timeRangeCutoff(filters.time, nowSec, filters.after);
  if (!matchesSearchTime(entry.updatedAt, cutoff)) return false;
  if (!matchesDeskState(entry.deskState, filters.desk)) return false;
  return true;
}

export interface SearchIndexedOptions extends SearchFilters {
  now?: number;
}

/** 基于预建索引的本地话题搜索（纯 T 号 O(1) 直达，支持统一容错匹配与层级/状态/时间/desk_state 结构化筛选） */
export function searchTopicsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  limit: number,
  scopeOrOpts: string | SearchIndexedOptions = 'all',
): IndexedTopic[] {
  if (limit <= 0) return [];
  const opts: SearchIndexedOptions = typeof scopeOrOpts === 'string' ? { scope: scopeOrOpts } : scopeOrOpts;
  const filters: NormalizedSearchFilters = normalizeSearchFilters(opts);
  const nowSec: number = opts.now ?? Math.floor(Date.now() / 1000);
  const hasFilters: boolean = filters.scope !== 'all' || filters.layer !== 'all' || filters.status !== 'all' || filters.time !== 'all' || filters.after > 0 || filters.desk !== 'all';
  if (!terms.length) {
    if (!hasFilters) return [];
    const pool: readonly IndexedTopic[] = filters.layer === 'butler'
      ? (index.butlerEntry ? [index.butlerEntry] : [])
      : filters.layer === 'project'
        ? index.leadEntries
        : index.topics;
    return pool
      .filter((entry: IndexedTopic) => indexedTopicMatchesFilters(entry, filters, index.projectIds, nowSec, index.groupProjectIds))
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, limit);
  }
  // 纯 T 号查询：O(1) 哈希直达（仅常规话题层级）
  if (terms.length === 1 && terms[0].code && terms[0].number !== null && filters.layer !== 'butler' && filters.layer !== 'project') {
    const direct: IndexedTopic | undefined = index.byNumber.get(terms[0].number);
    return direct && indexedTopicMatchesFilters(direct, filters, index.projectIds, nowSec, index.groupProjectIds) ? [direct] : [];
  }
  const scored: { entry: IndexedTopic; tier: number }[] = [];
  const pool: readonly IndexedTopic[] = filters.layer === 'butler'
    ? (index.butlerEntry ? [index.butlerEntry] : [])
    : filters.layer === 'project'
      ? index.leadEntries
      : index.topics;
  const termCompacts: string[] = terms.map((t: SearchTerm) => compactSearchText(t.text));
  const matchedKeys = new Set<string>();
  const fuzzyCandidates: IndexedTopic[] = [];
  const canFuzzy: boolean = terms.some((t: SearchTerm) => !t.code && (t.text.length >= 3));

  for (let i = 0; i < pool.length; i += 1) {
    const entry: IndexedTopic = pool[i];
    if (hasFilters && !indexedTopicMatchesFilters(entry, filters, index.projectIds, nowSec, index.groupProjectIds)) continue;
    const fastTier: number = fastTopicTier(
      terms,
      termCompacts,
      entry.number,
      entry.titleLower,
      entry.ownLower,
      entry.ownCompact,
      entry.projectLower,
      entry.projectCompact,
    );
    if (fastTier >= 0) {
      scored.push({ entry, tier: fastTier });
      matchedKeys.add(entry.key);
    } else if (canFuzzy) {
      fuzzyCandidates.push(entry);
    }
  }
  // 精确与去分隔符命中不足 limit 时，再对剩余候选做容错/长短提交号兜底（保证正常键入零额外开销）
  if (scored.length < limit && fuzzyCandidates.length > 0) {
    for (let i = 0; i < fuzzyCandidates.length; i += 1) {
      const entry: IndexedTopic = fuzzyCandidates[i];
      if (matchedKeys.has(entry.key)) continue;
      const outcome: TopicMatchOutcome = indexedTopicMatch(entry, terms);
      if (outcome.matched) scored.push({ entry, tier: outcome.tier });
    }
  }
  scored.sort((a, b) => {
    if (a.tier !== b.tier) return a.tier - b.tier;
    if (a.entry.sortKey !== b.entry.sortKey) return a.entry.sortKey - b.entry.sortKey;
    const pinDiff: number = Number(b.entry.pinnedAt > 0) - Number(a.entry.pinnedAt > 0);
    if (pinDiff !== 0) return pinDiff;
    if (a.entry.inFlight && b.entry.inFlight) return compareRunningTopics(a.entry.topic, b.entry.topic);
    return b.entry.activityAt - a.entry.activityAt || byNumberDesc(a.entry.topic, b.entry.topic);
  });
  return scored.slice(0, limit).map((x) => x.entry);
}

/** 侧栏筛选与 ⌘K / 搜索页共用统一拆词、工程字段与容错打分：先走零分配快路径，仅未命中且含 ≥3 字词时回落容错打分（-1 表示未命中） */
export function matchSidebarTopicTier(
  index: SnapshotSearchIndex,
  topic: SnapshotTopic,
  terms: readonly SearchTerm[],
  termCompacts?: readonly string[],
): number {
  if (!terms.length) return 0;
  const compacts: readonly string[] = termCompacts ?? terms.map((t: SearchTerm) => compactSearchText(t.text));
  const canFuzzy: boolean = terms.some((t: SearchTerm) => !t.code && t.text.length >= 3);
  const entry: IndexedTopic | undefined = index.byKey.get(topic.key);
  if (entry) {
    const fast: number = fastTopicTier(
      terms,
      compacts,
      entry.number,
      entry.titleLower,
      entry.ownLower,
      entry.ownCompact,
      entry.projectLower,
      entry.projectCompact,
    );
    if (fast >= 0) return fast;
    if (!canFuzzy) return -1;
    const outcome: TopicMatchOutcome = indexedTopicMatch(entry, terms);
    return outcome.matched ? outcome.tier : -1;
  }
  const own: OwnTextCache = getOwnText(topic);
  const projTitle: string = topic.project_key ? (index.projectMap.get(topic.project_key)?.title ?? '') : '';
  const projLower: string = projTitle.toLowerCase();
  const projCompact: string = projLower ? compactSearchText(projLower) : '';
  const fast: number = fastTopicTier(
    terms,
    compacts,
    topic.number,
    own.titleLower,
    own.ownLower,
    own.ownCompact,
    projLower,
    projCompact,
  );
  if (fast >= 0) return fast;
  if (!canFuzzy) return -1;
  const outcome: TopicMatchOutcome = topicFieldMatch(terms, topic.number, {
    titleLower: own.titleLower,
    gistLower: own.gistLower,
    projectLower: projLower,
    chatLower: own.chatLower,
    repoLower: own.repoLower,
    commitsLower: own.commitsLower,
    deliveryLower: own.deliveryLower,
    artifactLower: own.artifactLower,
    ownLower: own.ownLower,
    ownCompact: own.ownCompact,
    projectCompact: projCompact,
  });
  return outcome.matched ? outcome.tier : -1;
}

/** 侧栏专项匹配：与 searchProjectsIndexed 共用统一多词容错口径 */
export function matchSidebarProject(project: SnapshotProject, terms: readonly SearchTerm[]): boolean {
  if (!terms.length || terms.some((x: SearchTerm) => x.code)) return false;
  const pt: CachedProjectText = getProjectText(project);
  for (let j = 0; j < terms.length; j += 1) {
    if (termMatchQuality(terms[j].text, pt.hayLower, pt.hayCompact) < 0) return false;
  }
  return true;
}

/** 基于预建索引的本地专项搜索（支持多词容错与时间筛选） */
export function searchProjectsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  limit: number,
  opts?: { time?: SearchFilters['time']; after?: number; now?: number; layer?: SearchFilters['layer'] },
): SnapshotProject[] {
  if (!terms.length || limit <= 0 || terms.some((x: SearchTerm) => x.code)) return [];
  const cutoff: number = opts?.time || opts?.after
    ? timeRangeCutoff(opts.time ?? 'all', opts.now ?? Math.floor(Date.now() / 1000), opts.after ?? 0)
    : 0;
  const excludeGroups: boolean = opts?.layer === 'project';
  const matched: Array<{ item: IndexedProject; quality: number; titleHit: boolean }> = [];
  for (let i = 0; i < index.projects.length; i += 1) {
    const p: IndexedProject = index.projects[i];
    if (excludeGroups && p.project.mode === 'group') continue;
    if (cutoff > 0 && p.updatedAt < cutoff) continue;
    let ok = true;
    let worstQ = 0;
    for (let j = 0; j < terms.length; j += 1) {
      const q: number = termMatchQuality(terms[j].text, p.hayLower, p.hayCompact);
      if (q < 0) {
        ok = false;
        break;
      }
      if (q > worstQ) worstQ = q;
    }
    if (ok) {
      matched.push({
        item: p,
        quality: worstQ,
        titleHit: termMatchQuality(terms[0].text, p.titleLower) >= 0,
      });
    }
  }
  matched.sort(
    (a, b) =>
      a.quality - b.quality
      || Number(b.titleHit) - Number(a.titleHit)
      || b.item.steadyAt - a.item.steadyAt
      || a.item.key.localeCompare(b.item.key),
  );
  return matched.slice(0, limit).map((x) => x.item.project);
}

/* ---- 记忆标题表预建小写索引（供 ⌘K 与搜索页共用，与 memoryCenter.searchTitles 同口径） ---- */

type MemoryTitleRow = NonNullable<MemoryIndex['titles']>[number];

const MEMORY_KINDS: readonly MemoryKind[] = ['rule', 'decision', 'note'];

export interface IndexedMemoryTitle {
  raw: MemoryTitleRow;
  code: string;
  title: string;
  key: string;
  kind?: MemoryKind;
  codeLower: string;
  titleLower: string;
  hayLower: string;
  hayCompact: string;
}

const memoryIndexCache = new WeakMap<readonly MemoryTitleRow[], readonly IndexedMemoryTitle[]>();

export function getMemorySearchIndex(titles: readonly MemoryTitleRow[]): readonly IndexedMemoryTitle[] {
  const cached: readonly IndexedMemoryTitle[] | undefined = memoryIndexCache.get(titles);
  if (cached) return cached;
  const built: IndexedMemoryTitle[] = [];
  for (let i = 0; i < titles.length; i += 1) {
    const row: MemoryTitleRow = titles[i];
    if (!Array.isArray(row) || row.length < 3) continue;
    const code: string = String(row[0]);
    const title: string = String(row[1]);
    const key: string = String(row[2]);
    const rawKind: unknown = row[3];
    const kind: MemoryKind | undefined = MEMORY_KINDS.includes(rawKind as MemoryKind) ? (rawKind as MemoryKind) : undefined;
    const codeLower: string = code.toLowerCase();
    const titleLower: string = title.toLowerCase();
    const hayLower = `${codeLower} ${titleLower}`;
    built.push({
      raw: row,
      code,
      title,
      key,
      ...(kind ? { kind } : {}),
      codeLower,
      titleLower,
      hayLower,
      hayCompact: compactSearchText(hayLower),
    });
  }
  memoryIndexCache.set(titles, built);
  return built;
}

export function searchMemoryIndexed(
  titles: MemoryIndex['titles'] | null | undefined,
  query: string,
  limit = 8,
  projects: ReadonlySet<string> = new Set(),
): TitleHit[] {
  const q: string = query.trim().toLowerCase();
  const terms: SearchTerm[] = searchTerms(query);
  if (!q || !terms.length || !titles?.length) return [];
  const indexed: readonly IndexedMemoryTitle[] = getMemorySearchIndex(titles);
  const scored: { item: IndexedMemoryTitle; rank: number }[] = [];
  for (let i = 0; i < indexed.length; i += 1) {
    const it: IndexedMemoryTitle = indexed[i];
    let rank = -1;
    if (it.codeLower === q) rank = 0;
    else if (it.codeLower.startsWith(q)) rank = 1;
    else if (it.titleLower.startsWith(q)) rank = 2;
    else if (it.titleLower.includes(q)) rank = 3;
    else if (terms.every((x: SearchTerm) => it.hayLower.includes(x.text))) rank = 4;
    else if (terms.every((x: SearchTerm) => termMatchQuality(x.text, it.hayLower, it.hayCompact) >= 0)) rank = 5;
    if (rank >= 0) scored.push({ item: it, rank });
  }
  scored.sort((a, b) => a.rank - b.rank);
  const out: TitleHit[] = [];
  const cap: number = Math.min(limit, scored.length);
  for (let i = 0; i < cap; i += 1) {
    const it: IndexedMemoryTitle = scored[i].item;
    out.push({
      code: it.code,
      title: it.title,
      key: it.key,
      ...(it.kind ? { kind: it.kind } : {}),
      scope: titleScope(it.raw, projects),
    });
  }
  return out;
}

/* 搜索命中片段的纯文本：服务端按命中位置截一段原文，截到的是 Markdown 源码，
 * 链接写成 [文字](网址)、图片写成 ![说明](网址)，片段开头还常常从链接中间截起（“档](https://…) 走”）。
 * 照读者看到的样子只留文字：链接和图片留方括号里的字，截断的半截链接去掉网址那段（片段也可能从网址中间截起：“le.com/docs) 走”）；
 * 去掉行首无序列表前缀、压平后落到句中的任务清单框、强调/删除线/波浪围栏/代码/标题/引用记号，表格行的竖线和分隔线换成空格，
 * 去掉字体里没有字形、只会画成豆腐块（▯、□ 一类方框）的字符：
 * 控制字符、零宽字符、私用区、替换字符 U+FFFD、方框本身 U+25AF；最后压平换行与连续空白。 */
const MD_IMAGE = /!\[([^\]\n]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/gu;
const MD_LINK = /\[([^\]\n]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/gu;
/** 片段从链接中间截起：开头没有配对 [ 的“文字](网址)”，留文字 */
const MD_HEAD_LINK = /^([^[\n]*?)\]\([^)\s]*(?:\s+"[^"]*")?\)/u;
/** 片段从网址中间截起：开头一串带 / 的、以 ) 收尾的网址尾巴（兼容更早对话前导 …） */
const MD_HEAD_URL = /^(…)?[ \t]*[^\s()[\]]*\/[^\s()[\]]*\)[ \t]*/u;
/** 片段截在链接网址或标题中间：结尾“[文字](https://exa”或带尾随 …，留文字 */
const MD_TAIL_LINK = /!?\[([^\]\n]*)\]\([^)\s…\n]*(?:\s+"[^"…\n]*)?(…)?$/u;
/** 行首无序列表与任务清单前缀（“- ”、“* ”、“+ ”、“- [ ] ”），含更早对话前导 … 后紧跟的列表符；不动正文里的连字符 */
const MD_LIST = /(^…?|\n)[ \t]*(?:>[ \t]*)*[-*+][ \t]+(?:\[[ xX]\][ \t]+)?/gu;
/** 服务端把换行压成了空格，行首的任务清单落到句中（“… - [ ] 待补”）：带方框的才认，句中单个“ - ”可能是破折号，不动 */
const MD_TASK = /(^|\s)[-*+][ \t]+\[[ xX]\](?=\s|$)/gu;
const MD_MARKS = /[*`#>]+|~{2,}/gu;
const MD_TABLE = /\s*\|\s*|:?-{3,}:?|(?<=^|[\s|])(?::--+|--+:|:-+:)(?=$|[\s|])/gu;
const TOFU = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u200B-\u200F\u2060-\u2064\uFEFF\uE000-\uF8FF\uFFFD\u25AF]/gu;

export function snippetText(raw: string): string {
  return raw
    .replace(MD_IMAGE, '$1')
    .replace(MD_LINK, '$1')
    .replace(MD_HEAD_LINK, '$1')
    .replace(MD_HEAD_URL, '$1')
    .replace(MD_TAIL_LINK, '$1$2')
    .replace(MD_LIST, '$1')
    .replace(MD_TASK, '$1')
    .replace(MD_MARKS, '')
    .replace(MD_TABLE, ' ')
    .replace(TOFU, '')
    .replace(/\s+/gu, ' ')
    .trim()
    .replace(/^… /u, '…')
    .replace(/ …$/u, '…');
}
