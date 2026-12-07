/** 手机一级两标签主界面（消息大厅 + 看板）共用的数据选择、计数口径与短模型名纯函数。
 *  大厅、看板与两标签底栏一律从此模块取计数，确保要处理 / 等你 / 停住与卡住 / 有结果 / 在做 / 置顶去重 100% 自洽。 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { pinnedTopics } from '@client/src/data/topicPins';
import { plainPreview } from './briefOne';
import { byMember, groupTag, sideGroups, starterWords, type SideGroup } from './groups';
import { steadyAt, toneWord, type ToneKey } from './lib';
import { formatModelName } from './modelName';
import { asks, haltWords, isHalted, leadOf, ownTopics, projectNote, projectPill, type Asks } from './projectData';
import { openQuestionKeys, selectProjectStatus, selectRunningTopics, selectTopicView, selectUnreadResults } from './topicSelectors';

export type LobbyFilter = 'all' | 'waiting' | 'running' | 'result';

export const LOBBY_FILTERS: readonly { key: LobbyFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'waiting', label: '要处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
];

export interface MobileBoardCounts {
  asks: Asks;
  waiting: SnapshotTopic[];
  stopped: SnapshotTopic[];
  halted: SnapshotProject[];
  stuck: SnapshotTopic[];
  unread: SnapshotTopic[];
  running: SnapshotTopic[];
  waitingCount: number;
  stoppedCount: number;
  stuckCount: number;
  stoppedAndStuckCount: number;
  actTotal: number;
  unreadResults: number;
  runningCount: number;
  lobbyUnread: number;
}

/** 统一计算手机看板、消息大厅与底部两标签角标的各状态清单与计数（按优先级严格去重，单一数据源） */
export function computeMobileBoardCounts(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>,
  now: number,
  live: boolean,
): MobileBoardCounts {
  const qKeys: Set<string> = openQuestionKeys(snap);
  const found: Asks = asks(snap, now);
  const seenKeys = new Set<string>();
  const takeUnique = (list: readonly SnapshotTopic[]): SnapshotTopic[] =>
    list.filter((t: SnapshotTopic) => {
      if (seenKeys.has(t.key)) return false;
      seenKeys.add(t.key);
      return true;
    });
  const waiting: SnapshotTopic[] = takeUnique(found.waiting);
  const stopped: SnapshotTopic[] = takeUnique(found.stopped);
  const stuck: SnapshotTopic[] = live ? takeUnique(found.stuck) : [];
  const halted: SnapshotProject[] = found.projects;
  const dedupedAsks: Asks = { ...found, waiting, stopped, stuck };
  const unread: SnapshotTopic[] = takeUnique(selectUnreadResults(snap, { qKeys, now, live }));
  const running: SnapshotTopic[] = takeUnique(selectRunningTopics(snap, { qKeys, now, live }));
  const waitingCount: number = waiting.length;
  const stoppedCount: number = stopped.length + halted.length;
  const stuckCount: number = stuck.length;
  const stoppedAndStuckCount: number = stoppedCount + stuckCount;
  const actTotal: number = waitingCount + stoppedAndStuckCount;
  const unreadResults: number = unread.length;
  const runningCount: number = running.length;
  const lobbyUnread: number = unreadResults + waitingCount + stoppedCount;
  return {
    asks: dedupedAsks,
    waiting,
    stopped,
    halted,
    stuck,
    unread,
    running,
    waitingCount,
    stoppedCount,
    stuckCount,
    stoppedAndStuckCount,
    actTotal,
    unreadResults,
    runningCount,
    lobbyUnread,
  };
}

export interface LobbyPinnedItem {
  key: string;
  to: string;
  number: number | null;
  title: string;
  tone: ToneKey;
  word: string;
  topic: SnapshotTopic;
}

export interface LobbyFeedItem {
  key: string;
  kind: 'butler' | 'project' | 'topic';
  to: string;
  name: string;
  preview: string;
  tone: ToneKey;
  word: string;
  at: number;
  unread: number;
  avatar?: string;
  number?: number | null;
  topic?: SnapshotTopic;
  project?: SnapshotProject;
}

export interface MobileLobbyView {
  counts: MobileBoardCounts;
  pinned: LobbyPinnedItem[];
  feed: LobbyFeedItem[];
  earlierProjects: LobbyFeedItem[];
  groups: SideGroup[];
}

function matchesLobbyFilter(tone: ToneKey, unread: number, filter: LobbyFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'waiting') return tone === 'waiting' || tone === 'stopped' || tone === 'stuck';
  if (filter === 'running') return tone === 'running' || tone === 'queued';
  return tone === 'result' || unread > 0;
}

function urgencyRank(tone: ToneKey): number {
  if (tone === 'waiting') return 0;
  if (tone === 'stopped') return 1;
  if (tone === 'stuck') return 2;
  if (tone === 'running') return 3;
  if (tone === 'queued') return 4;
  if (tone === 'result') return 5;
  return 6;
}

function topicPreview(t: SnapshotTopic, projectMap: ReadonlyMap<string, SnapshotProject>): string {
  const proj: SnapshotProject | undefined = t.project_key ? projectMap.get(t.project_key) : undefined;
  const body: string = plainPreview(t.latest || '') || t.progress?.phase || '';
  const parts: string[] = [
    proj?.title ?? '',
    groupTag(t),
    byMember(t) ? starterWords(t) : '',
    body,
  ].filter((x: string) => x.length > 0);
  return parts.join(' · ') || '还没有新消息';
}

/** 构造手机一级「消息大厅」视图：置顶纵排去重 + 管家/活跃专项/普通话题统一流 + 更早的专项折叠 + 群聊 */
export function buildMobileLobby(
  snap: SnapshotResponse,
  now: number,
  live: boolean,
  filter: LobbyFilter = 'all',
  pinnedKeysOverride?: ReadonlySet<string>,
): MobileLobbyView {
  const counts: MobileBoardCounts = computeMobileBoardCounts(snap, now, live);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const projectMap = new Map<string, SnapshotProject>(snap.projects.map((p: SnapshotProject) => [p.key, p]));
  const plainTopics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');

  const rawPinned: SnapshotTopic[] = pinnedKeysOverride
    ? plainTopics.filter((t: SnapshotTopic) => pinnedKeysOverride.has(t.key))
        .sort((a: SnapshotTopic, b: SnapshotTopic) => (a.pinned_at ?? Number.MAX_SAFE_INTEGER) - (b.pinned_at ?? Number.MAX_SAFE_INTEGER) || b.updated_at - a.updated_at)
    : pinnedTopics(plainTopics);

  const pinned: LobbyPinnedItem[] = rawPinned.map((t: SnapshotTopic): LobbyPinnedItem => {
    const view = selectTopicView(t, { qKeys, now, live });
    return {
      key: t.key,
      to: `/topics/${encodeURIComponent(t.key)}`,
      number: t.number,
      title: t.title,
      tone: view.tone,
      word: view.word,
      topic: t,
    };
  });

  // 「全部」模式下置顶项单独钉在顶部并从下方会话流严格去重；按状态筛选时不展示置顶区，直接在筛选流内显示所有命中项
  const dedupKeys = new Set<string>(filter === 'all' ? pinned.map((p: LobbyPinnedItem) => p.key) : []);
  const feed: LobbyFeedItem[] = [];
  const earlierProjects: LobbyFeedItem[] = [];

  // 1. 管家（真实头像）
  if (snap.butler_key) {
    const bt: SnapshotTopic | undefined = snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key);
    if (bt) {
      const bv = selectTopicView(bt, { qKeys, now, live });
      const activeLeads: number = counts.running.filter((t: SnapshotTopic) => t.kind === 'lead').length;
      const preview: string = plainPreview(bt.latest || '')
        || (activeLeads > 0 ? `${activeLeads} 位负责人在做` : '发消息交代任务，或输入 @ 提及成员');
      const unread: number = bv.waiting ? 1 : 0;
      if (matchesLobbyFilter(bv.tone, unread, filter)) {
        feed.push({
          key: `butler:${bt.key}`,
          kind: 'butler',
          to: '/butler',
          name: '管家',
          preview,
          tone: bv.tone,
          word: bv.word,
          at: bt.updated_at,
          unread,
          avatar: 'butler',
          topic: bt,
        });
      }
    }
  }

  // 2. 专项（活跃/停住的专项进主流，已结束/已收起进底部折叠区「更早的专项」）
  const activeProjItems: LobbyFeedItem[] = [];
  for (const p of snap.projects) {
    const st = selectProjectStatus(p);
    const topics: SnapshotTopic[] = ownTopics(snap, p);
    const lead: SnapshotTopic | undefined = leadOf(snap, p);
    const pill = projectPill(
      p,
      topics.map((x: SnapshotTopic) => selectTopicView(x, { qKeys, now, live }).tone),
      lead,
      { qKeys, now, live },
    );
    const unreadTopics: number = topics.filter((x: SnapshotTopic) => selectTopicView(x, { qKeys, now, live }).unreadResult).length;
    const waitingTopics: number = topics.filter((x: SnapshotTopic) => selectTopicView(x, { qKeys, now, live }).waiting).length
      + (lead && selectTopicView(lead, { qKeys, now, live }).waiting ? 1 : 0);
    const unread: number = waitingTopics + unreadTopics + (isHalted(p) ? 1 : 0);
    const latestAt: number = Math.max(
      p.updated_at,
      lead?.updated_at ?? 0,
      ...topics.map((x: SnapshotTopic) => x.updated_at),
    );
    const preview: string = isHalted(p)
      ? haltWords(p)
      : plainPreview(lead?.latest || '') || projectNote(p) || (topics.length ? `${topics.length} 个话题` : '点开和负责人说');
    const item: LobbyFeedItem = {
      key: `project:${p.key}`,
      kind: 'project',
      to: `/projects/${encodeURIComponent(p.key)}`,
      name: p.title,
      preview,
      tone: pill.tone,
      word: pill.text || toneWord(pill.tone),
      at: latestAt,
      unread,
      avatar: p.avatar,
      project: p,
    };
    const isEarlier: boolean = st.finished || st.cancelled || st.folded || st.ownerStopped;
    if (isEarlier && !isHalted(p)) {
      earlierProjects.push(item);
    } else if (matchesLobbyFilter(item.tone, item.unread, filter)) {
      activeProjItems.push(item);
    }
  }
  activeProjItems.sort((a: LobbyFeedItem, b: LobbyFeedItem) => urgencyRank(a.tone) - urgencyRank(b.tone) || b.at - a.at);
  earlierProjects.sort((a: LobbyFeedItem, b: LobbyFeedItem) => b.at - a.at);
  feed.push(...activeProjItems);

  // 3. 普通话题（在「全部」视图下严格排除置顶项，零重复）
  const topicItems: LobbyFeedItem[] = [];
  for (const t of plainTopics) {
    if (dedupKeys.has(t.key)) continue;
    const tv = selectTopicView(t, { qKeys, now, live });
    const unread: number = tv.unreadResult || tv.waiting || tv.stopped ? 1 : 0;
    if (!matchesLobbyFilter(tv.tone, unread, filter)) continue;
    topicItems.push({
      key: `topic:${t.key}`,
      kind: 'topic',
      to: `/topics/${encodeURIComponent(t.key)}`,
      name: t.title,
      preview: topicPreview(t, projectMap),
      tone: tv.tone,
      word: tv.word,
      at: t.updated_at,
      unread,
      number: t.number,
      topic: t,
    });
  }
  topicItems.sort((a: LobbyFeedItem, b: LobbyFeedItem) => urgencyRank(a.tone) - urgencyRank(b.tone) || b.at - a.at);
  feed.push(...topicItems);

  // 4. 群聊分组摘要
  const actKeys = new Set<string>(counts.waiting.map((t: SnapshotTopic) => t.key));
  const stopKeys = new Set<string>([...counts.stopped, ...counts.stuck].map((t: SnapshotTopic) => t.key));
  const runKeys = new Set<string>(counts.running.map((t: SnapshotTopic) => t.key));
  const groups: SideGroup[] = sideGroups(
    plainTopics,
    (t: SnapshotTopic) => actKeys.has(t.key),
    (t: SnapshotTopic) => stopKeys.has(t.key),
    (t: SnapshotTopic) => runKeys.has(t.key),
    steadyAt,
  );

  return { counts, pinned, feed, earlierProjects, groups };
}

/** 手机次行模型短签（375px SE3 与 402px 双钮态不截断）：如 "Opus 5.5" / "Neon" / "GPT-5.2" */
export function shortModelLabel(raw: string | null | undefined): string {
  const formatted: string = formatModelName(raw);
  if (!formatted) return '模型';
  const tail: string = formatted.includes('·')
    ? formatted.split('·').map((s: string) => s.trim()).filter(Boolean).pop() ?? formatted
    : formatted;
  if (/neon/iu.test(tail)) return 'Neon';
  const opus = /\b(opus(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (opus) return opus[1].replace(/^opus/iu, 'Opus');
  const sonnet = /\b(sonnet(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (sonnet) return sonnet[1].replace(/^sonnet/iu, 'Sonnet');
  const haiku = /\b(haiku(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (haiku) return haiku[1].replace(/^haiku/iu, 'Haiku');
  const gpt = /\b(GPT-\d+(?:\.\d+)?)/iu.exec(tail);
  if (gpt) return gpt[1].toUpperCase();
  const gemini = /\b(Gemini\s+\d+(?:\.\d+)?(?:\s+\w+)?)/iu.exec(tail);
  if (gemini) return gemini[1].replace(/^gemini/iu, 'Gemini');
  return tail.replace(/^Claude\s+/iu, '').trim() || '模型';
}
