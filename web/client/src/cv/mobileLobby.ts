/** 手机一级两标签主界面（消息大厅 + 看板）共用的数据选择、计数口径与短模型名纯函数。
 *  大厅、看板与两标签底栏一律从此模块取计数，确保要处理 / 等你 / 停住与卡住 / 有结果 / 在做 / 置顶去重 100% 自洽。 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic, TidyData, TidyProposal } from '@shared/api.interface';
import { pinnedTopics } from '@client/src/data/topicPins';
import { plainPreview } from './briefOne';
import { byMember, groupTag, sideGroups, starterWords, type SideGroup } from './groups';
import { byNumberDesc, toneWord, type ToneKey } from './lib';
import { formatModelName } from './modelName';
import { asks, haltWords, isHalted, leadOf, ownTopics, projectNote, projectPill, type Asks } from './projectData';
import {
  compareRunningTopics,
  compareTopicsByRecent,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRunningTopics,
  selectTopicSteadyAt,
  selectTopicView,
  selectUnreadResults,
} from './topicSelectors';

export type LobbyFilter = 'all' | 'projects' | 'waiting' | 'running' | 'result';

export const LOBBY_FILTERS: readonly { key: LobbyFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'projects', label: '专项' },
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
  proposals: TidyProposal[];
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
  tidy?: Pick<TidyData, 'proposals'> | null,
): MobileBoardCounts {
  const qKeys: Set<string> = openQuestionKeys(snap);
  const found: Asks = asks(snap, now, tidy);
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
  const proposals: TidyProposal[] = found.proposals;
  const dedupedAsks: Asks = { ...found, waiting, stopped, stuck, proposals };
  const unread: SnapshotTopic[] = takeUnique(selectUnreadResults(snap, { qKeys, now, live }));
  const running: SnapshotTopic[] = takeUnique(selectRunningTopics(snap, { qKeys, now, live }));
  const waitingCount: number = waiting.length + proposals.length;
  const stoppedCount: number = stopped.length + halted.length;
  const stuckCount: number = stuck.length;
  const stoppedAndStuckCount: number = stoppedCount + stuckCount;
  const actTotal: number = waitingCount + stoppedAndStuckCount;
  const unreadResults: number = unread.length;
  const runningCount: number = running.length;
  // 底部两标签严格分工去重：「看板」只计要处理（actTotal），「消息」只计互斥的未读新结果（unreadResults），不再重复计入等你/停住项
  const lobbyUnread: number = unreadResults;
  return {
    asks: dedupedAsks,
    waiting,
    stopped,
    halted,
    stuck,
    proposals,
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
  kind: 'butler' | 'activity' | 'project' | 'topic';
  to: string;
  name: string;
  preview: string;
  tone: ToneKey;
  word: string;
  at: number;
  unread: number;
  unreadTone?: 'blue' | 'muted';
  avatar?: string;
  number?: number | null;
  topic?: SnapshotTopic;
  project?: SnapshotProject;
}

export interface LobbyFilterCounts {
  projects: number;
  waiting: number;
  running: number;
  result: number;
}

export interface MobileLobbyView {
  counts: MobileBoardCounts;
  filterCounts: LobbyFilterCounts;
  pinned: LobbyPinnedItem[];
  feed: LobbyFeedItem[];
  earlierProjects: LobbyFeedItem[];
  groups: SideGroup[];
}

function matchesLobbyFilter(
  item: Pick<LobbyFeedItem, 'kind' | 'tone'>,
  filter: LobbyFilter,
  opts: { isUnreadResult?: boolean; leadRunning?: boolean } = {},
): boolean {
  if (filter === 'all') return true;
  if (filter === 'projects') return item.kind === 'project';
  if (filter === 'waiting') return item.tone === 'waiting' || item.tone === 'stopped' || item.tone === 'stuck';
  if (filter === 'running') return item.tone === 'running' || item.tone === 'queued' || Boolean(opts.leadRunning);
  return item.kind === 'topic' && (Boolean(opts.isUnreadResult) || item.tone === 'result');
}

function urgencyRank(tone: ToneKey): number {
  if (tone === 'waiting') return 0;
  if (tone === 'stopped') return 1;
  if (tone === 'stuck') return 2;
  if (tone === 'result') return 3;
  if (tone === 'running') return 4;
  if (tone === 'queued') return 5;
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
  tidy?: Pick<TidyData, 'proposals'> | null,
): MobileLobbyView {
  const counts: MobileBoardCounts = computeMobileBoardCounts(snap, now, live, tidy);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const unreadKeySet = new Set<string>(counts.unread.map((t: SnapshotTopic) => t.key));
  const topicOpts = { qKeys, now, live };
  const projectMap = new Map<string, SnapshotProject>(snap.projects.map((p: SnapshotProject) => [p.key, p]));
  const plainTopics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');

  const rawPinned: SnapshotTopic[] = pinnedKeysOverride
    ? plainTopics.filter((t: SnapshotTopic) => pinnedKeysOverride.has(t.key))
        .sort((a: SnapshotTopic, b: SnapshotTopic) => (a.pinned_at ?? Number.MAX_SAFE_INTEGER) - (b.pinned_at ?? Number.MAX_SAFE_INTEGER) || compareTopicsByRecent(a, b, topicOpts))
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
  const filterCounts: LobbyFilterCounts = { projects: snap.projects.length, waiting: 0, running: 0, result: 0 };
  const tally = (item: Pick<LobbyFeedItem, 'kind' | 'tone'>, opts: { isUnreadResult?: boolean; leadRunning?: boolean } = {}): void => {
    if (matchesLobbyFilter(item, 'waiting', opts)) filterCounts.waiting += 1;
    if (matchesLobbyFilter(item, 'running', opts)) filterCounts.running += 1;
    if (matchesLobbyFilter(item, 'result', opts)) filterCounts.result += 1;
  };

  // 1. 管家（方案 B：纯管家自身及直管独立话题摘要，不被无关专项负责人污染；未读数优先用跨端 room_unread.butler）
  const looseTopics: SnapshotTopic[] = plainTopics.filter((t: SnapshotTopic) => !t.project_key && !t.chat);
  const latestLoose: SnapshotTopic | undefined = [...looseTopics].sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at)[0];
  if (snap.butler_key) {
    const bt: SnapshotTopic | undefined = snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key);
    if (bt) {
      const bv = selectTopicView(bt, { qKeys, now, live });
      const looseView = latestLoose ? selectTopicView(latestLoose, topicOpts) : null;
      const looseEchoable: boolean = Boolean(
        latestLoose
        && looseView
        && (looseView.unreadResult || looseView.waiting || looseView.stopped || looseView.tone === 'done'),
      );
      const looseHint: string = latestLoose
        ? `${latestLoose.number ? `T${latestLoose.number} ` : ''}${plainPreview(latestLoose.latest || latestLoose.title)}`
        : '';
      const useLooseAsNewer: boolean = Boolean(looseEchoable && latestLoose && latestLoose.updated_at > bt.updated_at && looseHint);
      const preview: string = useLooseAsNewer
        ? looseHint
        : plainPreview(bt.latest || '')
          || looseHint
          || '一对一交代任务或查看直管独立话题';
      const roomButlerUnread: number = snap.room_unread?.butler ?? 0;
      const unread: number = Math.max(roomButlerUnread, bv.waiting ? 1 : 0);
      const item: LobbyFeedItem = {
        key: `butler:${bt.key}`,
        kind: 'butler',
        to: '/butler',
        name: '管家',
        preview,
        tone: bv.tone,
        word: bv.word,
        at: useLooseAsNewer && latestLoose ? latestLoose.updated_at : bt.updated_at,
        unread,
        unreadTone: 'blue',
        avatar: 'butler',
        topic: bt,
      };
      tally(item);
      if (matchesLobbyFilter(item, filter)) feed.push(item);
    }
  }

  // 1b. 全部动态（方案 B：固定紧贴「管家」下方；全局最新摘要 + 浅灰中性未读数，绝不叠加到底栏「消息」红点）
  if (filter === 'all') {
    const activityUnread: number = snap.room_unread?.activity ?? 0;
    const latestGlobal: SnapshotTopic | undefined = [...snap.topics]
      .filter((t: SnapshotTopic) => !t.chat)
      .sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at)[0];
    let activityPreview = '查看管家、负责人与话题全部动态';
    if (latestGlobal) {
      const snippet: string = plainPreview(latestGlobal.latest || '') || latestGlobal.title;
      if (latestGlobal.kind === 'butler') {
        activityPreview = `管家：${snippet}`;
      } else if (latestGlobal.kind === 'lead') {
        const projTitle: string = latestGlobal.project_key ? (projectMap.get(latestGlobal.project_key)?.title ?? '') : '';
        activityPreview = projTitle ? `${projTitle}负责人：${snippet}` : snippet;
      } else {
        const code: string = latestGlobal.number ? `T${latestGlobal.number}` : latestGlobal.title;
        activityPreview = `${code}：${snippet}`;
      }
    }
    feed.push({
      key: 'activity',
      kind: 'activity',
      to: '/activity',
      name: '全部动态',
      preview: activityPreview,
      tone: 'idle',
      word: '',
      at: latestGlobal?.updated_at ?? 0,
      unread: activityUnread,
      unreadTone: 'muted',
    });
  }

  // 2. 专项（活跃/停住的专项进主流，已结束/已收起进底部折叠区「更早的专项」；排位统一用稳定活跃时刻，屏蔽运行中心跳）
  const activeProjRows: { item: LobbyFeedItem; steady: number }[] = [];
  const earlierProjRows: { item: LobbyFeedItem; steady: number }[] = [];
  for (const p of snap.projects) {
    const st = selectProjectStatus(p);
    const topics: SnapshotTopic[] = ownTopics(snap, p);
    const lead: SnapshotTopic | undefined = leadOf(snap, p);
    const leadView = lead ? selectTopicView(lead, topicOpts) : null;
    const leadRunning: boolean = Boolean(leadView && !leadView.stopped && (leadView.doing || leadView.waiting));
    const pill = projectPill(
      p,
      topics.map((x: SnapshotTopic) => selectTopicView(x, topicOpts).tone),
      lead,
      topicOpts,
    );
    const unreadTopics: number = topics.filter((x: SnapshotTopic) => selectTopicView(x, topicOpts).unreadResult).length;
    const waitingTopics: number = topics.filter((x: SnapshotTopic) => selectTopicView(x, topicOpts).waiting).length
      + (leadView && leadView.waiting ? 1 : 0);
    const leadRoomUnread: number = snap.room_unread?.[`lead:${p.key}`] ?? 0;
    const unread: number = Math.max(waitingTopics + unreadTopics + (isHalted(p) ? 1 : 0), leadRoomUnread);
    const latestAt: number = Math.max(
      p.updated_at,
      lead?.updated_at ?? 0,
      ...topics.map((x: SnapshotTopic) => x.updated_at),
    );
    const steady: number = selectProjectSteadyAt(p, lead, topics, topicOpts);
    const isEarlier: boolean = st.finished || st.cancelled || st.folded || st.ownerStopped;
    const isHistorical: boolean = isEarlier && !isHalted(p);
    const preview: string = isHalted(p)
      ? haltWords(p)
      : plainPreview(lead?.latest || '') || projectNote(p) || (topics.length ? `${topics.length} 个话题` : isHistorical ? '查看专项记录' : '点开和负责人说');
    const histTone: ToneKey = st.finished ? 'done' : st.cancelled || st.ownerStopped ? 'cancelled' : 'idle';
    const item: LobbyFeedItem = {
      key: `project:${p.key}`,
      kind: 'project',
      to: `/projects/${encodeURIComponent(p.key)}`,
      name: p.title,
      preview,
      tone: isHistorical ? histTone : pill.tone,
      word: isHistorical ? (st.haltText || pill.text || toneWord(histTone)) : (pill.text || toneWord(pill.tone)),
      at: latestAt,
      unread,
      avatar: p.avatar,
      project: p,
    };
    if (isHistorical) {
      earlierProjRows.push({ item, steady });
    } else {
      tally(item, { leadRunning });
      if (matchesLobbyFilter(item, filter, { leadRunning })) {
        activeProjRows.push({ item, steady });
      }
    }
  }
  activeProjRows.sort((a, b) =>
    urgencyRank(a.item.tone) - urgencyRank(b.item.tone) || b.steady - a.steady || a.item.key.localeCompare(b.item.key),
  );
  earlierProjRows.sort((a, b) => b.steady - a.steady || a.item.key.localeCompare(b.item.key));
  earlierProjects.push(...earlierProjRows.map((x) => x.item));
  feed.push(...activeProjRows.map((x) => x.item));

  // 3. 普通话题（在「全部」视图下严格排除置顶项，零重复；筛选角标按全部普通话题统一口径计数；运行中/排队/卡住同档脱离 updated_at 稳定排位）
  const topicItems: LobbyFeedItem[] = [];
  for (const t of plainTopics) {
    const tv = selectTopicView(t, topicOpts);
    const isUnreadResult: boolean = unreadKeySet.has(t.key);
    const unread: number = isUnreadResult || tv.waiting || tv.stopped ? 1 : 0;
    const item: LobbyFeedItem = {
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
    };
    tally(item, { isUnreadResult });
    if (dedupKeys.has(t.key)) continue;
    if (!matchesLobbyFilter(item, filter, { isUnreadResult })) continue;
    topicItems.push(item);
  }
  topicItems.sort((a: LobbyFeedItem, b: LobbyFeedItem) => {
    const rankDiff: number = urgencyRank(a.tone) - urgencyRank(b.tone);
    if (rankDiff !== 0) return rankDiff;
    if ((a.tone === 'running' || a.tone === 'queued' || a.tone === 'stuck') && a.topic && b.topic) {
      return compareRunningTopics(a.topic, b.topic);
    }
    if (b.at !== a.at) return b.at - a.at;
    return a.topic && b.topic ? byNumberDesc(a.topic, b.topic) : a.key.localeCompare(b.key);
  });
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
    (t: SnapshotTopic) => selectTopicSteadyAt(t, topicOpts),
  );

  return { counts, filterCounts, pinned, feed, earlierProjects, groups };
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
