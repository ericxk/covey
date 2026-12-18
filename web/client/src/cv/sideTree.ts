/** 电脑端侧栏与手机端工作台共用的树形分组纯计算层：
 *  按单一数据源将快照切成置顶、活跃专项、历史专项、管家独立话题、群聊与未编号话题，
 *  保证双端在活跃/历史判定、分组排序与失败话题静默退场上 100% 同源一致。 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { pinnedTopics } from '@client/src/data/topicPins';
import { byMember, sideGroups, topicAllows, type SideGroup } from './groups';
import { byNumberDesc } from './lib';
import { askCounts, asks, askSum, isHalted, stoppedSet, type Asks } from './projectData';
import {
  activeStoppedKeys,
  isLiveTopic,
  projectGroupCounts,
  resolveRetiredStoppedKeys,
  retireProjectGroupCounts,
  sortHotTopics,
} from './sideGroupTopics';
import {
  isLeadTopic,
  isOrdinaryTopic,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRunningTopics,
  selectTopicSteadyAt,
  selectTopicView,
  sortTopicsByRecent,
} from './topicSelectors';

const EMPTY_STRING_SET = new Set<string>();

function sameStringSet(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  if (a === b) return true;
  if (a.size !== b.size) return false;
  for (const k of a) if (!b.has(k)) return false;
  return true;
}

function reuseStringSet(next: Set<string>, prev: Set<string> | undefined): Set<string> {
  if (prev && sameStringSet(next, prev)) return prev;
  if (next.size === 0) return EMPTY_STRING_SET;
  return next;
}

function sameRefArray<T>(a: readonly T[], b: readonly T[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
}

function reuseRefArray<T>(next: T[], prev: T[] | undefined): T[] {
  return prev && sameRefArray(next, prev) ? prev : next;
}

function sameSideProject(a: SideProject, b: SideProject): boolean {
  return (
    a.p === b.p
    && a.lead === b.lead
    && a.leadWaiting === b.leadWaiting
    && a.leadRunning === b.leadRunning
    && a.leadLive === b.leadLive
    && a.waiting === b.waiting
    && a.stopped === b.stopped
    && a.stuck === b.stuck
    && a.running === b.running
    && a.last === b.last
    && a.steady === b.steady
    && sameRefArray(a.topics, b.topics)
  );
}

function sameSideGroup(a: SideGroup, b: SideGroup): boolean {
  return (
    a.key === b.key
    && a.name === b.name
    && a.left === b.left
    && a.waiting === b.waiting
    && a.stopped === b.stopped
    && a.running === b.running
    && a.steady === b.steady
    && sameRefArray(a.topics, b.topics)
  );
}

export interface SideTreeBase {
  topics: SnapshotTopic[];
  topicByKey: Map<string, SnapshotTopic>;
  qKeys: Set<string>;
  logoChars: number;
  a: Asks;
  act: number;
  stoppedKeys: Set<string>;
  running: number;
  groups: SideProject[];
  live: SideProject[];
  old: SideProject[];
  loose: SnapshotTopic[];
  pins: SnapshotTopic[];
}

export interface SideTreeView extends SideTreeBase {
  retiredStoppedKeys: Set<string>;
  alertStoppedKeys: Set<string>;
  hot: (t: SnapshotTopic) => boolean;
  looseMain: SnapshotTopic[];
  looseUnnumbered: SnapshotTopic[];
  looseHot: SnapshotTopic[];
  looseHotKeys: Set<string>;
  looseWaiting: number;
  looseStopped: number;
  looseStuck: number;
  looseRunning: number;
  chats: SideGroup[];
}

let lastBaseRef: SideTreeBase | null = null;
let lastProjectsByKey = new Map<string, SideProject>();
let lastRetireRef: SideTreeView | null = null;
let lastRetireProjectsByKey = new Map<string, SideProject>();
let lastChatsByKey = new Map<string, SideGroup>();

/** 安静的专项：没有等你、停住、在做的话题，且三天没动静（或已经做完、收起、手动停止） */
export const QUIET_DAYS = 3;

export interface SideProject {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  lead: SnapshotTopic | undefined;
  leadWaiting: boolean;
  leadRunning: boolean;
  leadLive: boolean;
  waiting: number;
  stopped: number;
  stuck: number;
  running: number;
  last: number;
  /** 排先后用的最近活动（steadyAt：在跑的话题不算），last 里在跑的话题每次同步都变 */
  steady: number;
}

export const p2done = (p: Pick<SnapshotProject, 'status' | 'status_reason'>, quietLong: boolean): boolean => {
  const st = selectProjectStatus(p);
  return st.closed || st.ownerStopped || quietLong;
};

export function splitSideProjects(groups: SideProject[], now: number): { live: SideProject[]; old: SideProject[] } {
  const quiet = (x: SideProject): boolean =>
    !x.waiting && !x.stopped && !x.stuck && !x.running && !isHalted(x.p) && p2done(x.p, now - x.last > QUIET_DAYS * 86400);
  const rank = (x: SideProject): number => (x.waiting || x.stopped || x.stuck || isHalted(x.p) ? 0 : x.running ? 1 : 2);
  const live: SideProject[] = groups.filter((x: SideProject) => !quiet(x)).sort((a: SideProject, b: SideProject) => rank(a) - rank(b) || b.steady - a.steady || a.p.key.localeCompare(b.p.key));
  const old: SideProject[] = groups.filter(quiet).sort((a: SideProject, b: SideProject) => b.last - a.last || a.p.key.localeCompare(b.p.key));
  return { live, old };
}

/** 侧栏与手机树形视图的全部分组和计数（纯计算）：单遍 O(T) 分桶，消除按专项重复扫全表 */
export function sideView(data: SnapshotResponse, now: number, tidy: Parameters<typeof asks>[2], snapLive = true): SideTreeBase {
  const ids = new Set<string>(data.projects.map((p: SnapshotProject) => p.key));
  const byProject = new Map<string, SnapshotTopic[]>();
  const leadByKey = new Map<string, SnapshotTopic>();
  const leadByProject = new Map<string, SnapshotTopic>();
  const topicByKey = new Map<string, SnapshotTopic>();
  const topics: SnapshotTopic[] = [];
  const looseRaw: SnapshotTopic[] = [];
  // 话题头像一样宽（按最长的号码，至少 T 加三位）：一列标题对成一条线，T7 和 T645 不会让标题错开
  let logoChars = 4;
  for (const t of data.topics) {
    if (isLeadTopic(t)) {
      leadByKey.set(t.key, t);
      if (t.project_key && !leadByProject.has(t.project_key)) leadByProject.set(t.project_key, t);
      continue;
    }
    if (!isOrdinaryTopic(t)) continue;
    topics.push(t);
    topicByKey.set(t.key, t);
    if (t.number) {
      const chars: number = String(t.number).length + 1;
      if (chars > logoChars) logoChars = chars;
    }
    if (t.project_key && ids.has(t.project_key)) {
      let bucket: SnapshotTopic[] | undefined = byProject.get(t.project_key);
      if (!bucket) {
        bucket = [];
        byProject.set(t.project_key, bucket);
      }
      bucket.push(t);
    }
    if ((!t.project_key || !ids.has(t.project_key)) && !t.chat) {
      looseRaw.push(t);
    }
  }
  const qKeys: Set<string> = reuseStringSet(openQuestionKeys(data), lastBaseRef?.qKeys);
  const found: Asks = asks(data, now, tidy, qKeys);
  const a: Asks = snapLive ? found : { ...found, stuck: [] };
  const stableAsks: Asks = lastBaseRef
    ? {
        waiting: reuseRefArray(a.waiting, lastBaseRef.a.waiting),
        stopped: reuseRefArray(a.stopped, lastBaseRef.a.stopped),
        stuck: reuseRefArray(a.stuck, lastBaseRef.a.stuck),
        projects: reuseRefArray(a.projects, lastBaseRef.a.projects),
        proposals: reuseRefArray(a.proposals, lastBaseRef.a.proposals),
      }
    : a;
  const act: number = askSum(askCounts(stableAsks));
  const stoppedKeys: Set<string> = reuseStringSet(stoppedSet(stableAsks), lastBaseRef?.stoppedKeys);
  const running: number = selectRunningTopics(data, { qKeys, now, live: snapLive }).length;
  const viewOpts = { qKeys, stoppedKeys, now, live: snapLive };
  const nextProjectsByKey = new Map<string, SideProject>();
  const rawGroups: SideProject[] = data.projects.map((p: SnapshotProject): SideProject => {
    const own: SnapshotTopic[] = sortTopicsByRecent(byProject.get(p.key) ?? [], viewOpts);
    const lead: SnapshotTopic | undefined = (p.lead_topic_key ? leadByKey.get(p.lead_topic_key) : undefined) ?? leadByProject.get(p.key);
    const counts = projectGroupCounts(own, lead, stoppedKeys, qKeys, snapLive);
    let last: number = Math.max(p.updated_at, lead ? lead.updated_at : 0);
    for (const t of own) if (t.updated_at > last) last = t.updated_at;
    const cand: SideProject = {
      p,
      topics: own,
      lead,
      ...counts,
      last,
      steady: selectProjectSteadyAt(p, lead, own, viewOpts),
    };
    const prevProj: SideProject | undefined = lastProjectsByKey.get(p.key);
    const stable: SideProject = prevProj && sameSideProject(prevProj, cand) ? prevProj : cand;
    nextProjectsByKey.set(p.key, stable);
    return stable;
  });
  lastProjectsByKey = nextProjectsByKey;
  const groups: SideProject[] = reuseRefArray(rawGroups, lastBaseRef?.groups);
  const split = splitSideProjects(groups, now);
  const live: SideProject[] = reuseRefArray(split.live, lastBaseRef?.live);
  const old: SideProject[] = reuseRefArray(split.old, lastBaseRef?.old);
  const loose: SnapshotTopic[] = reuseRefArray(sortTopicsByRecent(looseRaw, viewOpts), lastBaseRef?.loose);
  const pins: SnapshotTopic[] = reuseRefArray(pinnedTopics(topics), lastBaseRef?.pins);
  const out: SideTreeBase = {
    topics: reuseRefArray(topics, lastBaseRef?.topics),
    topicByKey,
    qKeys,
    logoChars,
    a: stableAsks,
    act,
    stoppedKeys,
    running,
    groups,
    live,
    old,
    loose,
    pins,
  };
  lastBaseRef = out;
  return out;
}

/** 轻量叠加上本机已看/同专项接管失败话题静默退场，避免点开失败话题触发整份快照 sideView 重算 */
export function applySideStoppedRetire(
  base: SideTreeBase,
  now: number,
  snapLive: boolean,
  stoppedSeen: Readonly<Record<string, string>>,
): SideTreeView {
  const { topics, qKeys, stoppedKeys, groups: rawGroups, loose } = base;
  const retiredStoppedKeys: Set<string> = reuseStringSet(
    resolveRetiredStoppedKeys(topics, stoppedKeys, stoppedSeen, { qKeys, live: snapLive }),
    lastRetireRef?.retiredStoppedKeys,
  );
  const alertStoppedKeys: Set<string> = retiredStoppedKeys.size === 0
    ? stoppedKeys
    : reuseStringSet(activeStoppedKeys(stoppedKeys, retiredStoppedKeys), lastRetireRef?.alertStoppedKeys);
  const viewOpts = { qKeys, stoppedKeys: alertStoppedKeys, now, live: snapLive };
  const nextRetireProjectsByKey = new Map<string, SideProject>();
  const rawGroupsNext: SideProject[] = retiredStoppedKeys.size === 0
    ? rawGroups
    : rawGroups.map((g: SideProject): SideProject => {
        const retired = retireProjectGroupCounts(
          {
            waiting: g.waiting,
            stopped: g.stopped,
            stuck: g.stuck,
            running: g.running,
            leadWaiting: g.leadWaiting,
            leadRunning: g.leadRunning,
            leadLive: g.leadLive,
          },
          g.topics,
          retiredStoppedKeys,
          qKeys,
          snapLive,
        );
        if (retired.stopped === g.stopped) {
          nextRetireProjectsByKey.set(g.p.key, g);
          return g;
        }
        const cand: SideProject = { ...g, stopped: retired.stopped };
        const prev: SideProject | undefined = lastRetireProjectsByKey.get(g.p.key);
        const stable: SideProject = prev && sameSideProject(prev, cand) ? prev : cand;
        nextRetireProjectsByKey.set(g.p.key, stable);
        return stable;
      });
  lastRetireProjectsByKey = nextRetireProjectsByKey;
  const groups: SideProject[] = reuseRefArray(rawGroupsNext, lastRetireRef?.groups);
  const splitNext = retiredStoppedKeys.size === 0
    ? { live: base.live, old: base.old }
    : splitSideProjects(groups, now);
  const live: SideProject[] = reuseRefArray(splitNext.live, lastRetireRef?.live);
  const old: SideProject[] = reuseRefArray(splitNext.old, lastRetireRef?.old);
  const hot = (t: SnapshotTopic): boolean => isLiveTopic(t, alertStoppedKeys, qKeys, snapLive, retiredStoppedKeys);
  const rawChats: SideGroup[] = sideGroups(
    topics,
    (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).waiting,
    (t: SnapshotTopic) => alertStoppedKeys.has(t.key),
    (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).doing,
    (t: SnapshotTopic) => selectTopicSteadyAt(t, viewOpts),
  );
  const nextChatsByKey = new Map<string, SideGroup>();
  const stabilizedChats: SideGroup[] = rawChats.map((g: SideGroup): SideGroup => {
    const prev: SideGroup | undefined = lastChatsByKey.get(g.key);
    const stable: SideGroup = prev && sameSideGroup(prev, g) ? prev : g;
    nextChatsByKey.set(g.key, stable);
    return stable;
  });
  lastChatsByKey = nextChatsByKey;
  const chats: SideGroup[] = reuseRefArray(stabilizedChats, lastRetireRef?.chats);

  // 单遍扫描 loose，消除 6 遍重复 filter + selectTopicView
  const looseWaitingKeys = new Set<string>();
  const looseHotRaw: SnapshotTopic[] = [];
  const looseMainRaw: SnapshotTopic[] = [];
  const looseUnnumberedRaw: SnapshotTopic[] = [];
  let looseStopped = 0;
  let looseStuck = 0;
  let looseRunning = 0;
  for (const t of loose) {
    const v = selectTopicView(t, { qKeys, stoppedKeys: alertStoppedKeys, live: snapLive });
    if (v.waiting) looseWaitingKeys.add(t.key);
    else if (alertStoppedKeys.has(t.key)) looseStopped += 1;
    else if (v.stuck && !v.stopped) looseStuck += 1;
    else if (v.doing && !v.stopped) looseRunning += 1;
    const isHot: boolean = !(retiredStoppedKeys.has(t.key) && !qKeys.has(t.key) && v.stopped && !v.waiting && !v.doing && !v.stuck && !v.unreadResult)
      && v.live;
    if (isHot) {
      looseHotRaw.push(t);
      looseMainRaw.push(t);
    } else if (t.number) {
      looseMainRaw.push(t);
    } else {
      looseUnnumberedRaw.push(t);
    }
  }
  const looseHot: SnapshotTopic[] = reuseRefArray(
    sortHotTopics(looseHotRaw, looseWaitingKeys, alertStoppedKeys),
    lastRetireRef?.looseHot,
  );
  const looseHotKeys: Set<string> = reuseStringSet(
    new Set<string>(looseHot.map((t: SnapshotTopic) => t.key)),
    lastRetireRef?.looseHotKeys,
  );
  const looseWaiting: number = looseWaitingKeys.size;
  const looseMain: SnapshotTopic[] = reuseRefArray(looseMainRaw, lastRetireRef?.looseMain);
  const looseUnnumbered: SnapshotTopic[] = reuseRefArray(looseUnnumberedRaw, lastRetireRef?.looseUnnumbered);
  const out: SideTreeView = {
    ...base,
    retiredStoppedKeys, alertStoppedKeys, groups, live, old, hot,
    looseMain, looseUnnumbered, looseHot, looseHotKeys, looseWaiting, looseStopped, looseStuck, looseRunning, chats,
  };
  lastRetireRef = out;
  return out;
}

/** 侧栏「等你」区默认展示条数（同置顶区 PIN_SHOWN = 5，绝不只折 1 条） */
export const WAITING_SHOWN = 5;

/** 侧栏「等你」区画几行：不超过 WAITING_SHOWN + 1 个全画，否则画 WAITING_SHOWN 个、其余折叠 */
export const waitingShown = (total: number, open: boolean): number =>
  (open || total <= WAITING_SHOWN + 1 ? total : WAITING_SHOWN);

/** 汇总侧栏「等你」区条目：复用 asks.waiting（按提问先后排，已含待答问题、等你开工、管家/负责人发问并排除同事发起的群话题），
 *  再补齐网页签处于 need_human（等你接手）且未停住、尚未在列表中的己方话题（去重、不随心跳抖动）。 */
export function selectSideWaitingTopics(
  waiting: readonly SnapshotTopic[],
  allTopics: readonly SnapshotTopic[],
  needHumanKeys?: ReadonlySet<string>,
  stoppedKeys?: ReadonlySet<string>,
): SnapshotTopic[] {
  if (!needHumanKeys || needHumanKeys.size === 0) return [...waiting];
  const seen = new Set<string>(waiting.map((t: SnapshotTopic) => t.key));
  const extras: SnapshotTopic[] = [];
  for (const t of allTopics) {
    if (!needHumanKeys.has(t.key) || seen.has(t.key)) continue;
    if (byMember(t) || !topicAllows(t, 'browser_op') || stoppedKeys?.has(t.key)) continue;
    seen.add(t.key);
    extras.push(t);
  }
  if (extras.length === 0) return [...waiting];
  extras.sort(byNumberDesc);
  return [...waiting, ...extras];
}

/** 收起窄轨最上方的活跃话题（最多 limit 个）：按 等你（含网页签待接手）→ 停住/可能卡住 → 在做/有结果 分档，同档按 T 号倒序 */
export function selectMiniHotTopics(
  topics: readonly SnapshotTopic[],
  hot: (t: SnapshotTopic) => boolean,
  opts: {
    waitingKeys: ReadonlySet<string>;
    stoppedKeys: ReadonlySet<string>;
    qKeys: ReadonlySet<string>;
    live: boolean;
    limit?: number;
  },
): SnapshotTopic[] {
  const limit: number = opts.limit ?? 12;
  const keyed: { t: SnapshotTopic; rank: number }[] = [];
  for (const t of topics) {
    if (!opts.waitingKeys.has(t.key) && !hot(t)) continue;
    let rank = 2;
    if (opts.waitingKeys.has(t.key)) rank = 0;
    else if (opts.stoppedKeys.has(t.key)) rank = 1;
    else {
      const v = selectTopicView(t, { qKeys: opts.qKeys, stoppedKeys: opts.stoppedKeys, live: opts.live });
      if (v.waiting) rank = 0;
      else if (v.stopped || v.stuck) rank = 1;
    }
    keyed.push({ t, rank });
  }
  keyed.sort((a, b) => a.rank - b.rank || byNumberDesc(a.t, b.t));
  return keyed.slice(0, limit).map((e) => e.t);
}
