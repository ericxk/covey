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
  compareTopicsByRecent,
  isLeadTopic,
  isOrdinaryTopic,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRunningTopics,
  selectTopicSteadyAt,
  selectTopicView,
} from './topicSelectors';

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
export function sideView(data: SnapshotResponse, now: number, tidy: Parameters<typeof asks>[2], snapLive = true) {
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
  const qKeys: Set<string> = openQuestionKeys(data);
  const found: Asks = asks(data, now, tidy);
  const a: Asks = snapLive ? found : { ...found, stuck: [] };
  const act: number = askSum(askCounts(a));
  const stoppedKeys: Set<string> = stoppedSet(a);
  const running: number = selectRunningTopics(data, { qKeys, now, live: snapLive }).length;
  const viewOpts = { qKeys, stoppedKeys, now, live: snapLive };
  const groups: SideProject[] = data.projects.map((p: SnapshotProject): SideProject => {
    const own: SnapshotTopic[] = (byProject.get(p.key) ?? [])
      .sort((x: SnapshotTopic, y: SnapshotTopic) => compareTopicsByRecent(x, y, viewOpts));
    const lead: SnapshotTopic | undefined = (p.lead_topic_key ? leadByKey.get(p.lead_topic_key) : undefined) ?? leadByProject.get(p.key);
    const counts = projectGroupCounts(own, lead, stoppedKeys, qKeys, snapLive);
    let last: number = Math.max(p.updated_at, lead ? lead.updated_at : 0);
    for (const t of own) if (t.updated_at > last) last = t.updated_at;
    return {
      p,
      topics: own,
      lead,
      ...counts,
      last,
      steady: selectProjectSteadyAt(p, lead, own, viewOpts),
    };
  });
  const { live, old } = splitSideProjects(groups, now);
  const loose: SnapshotTopic[] = looseRaw
    .sort((x: SnapshotTopic, y: SnapshotTopic) => compareTopicsByRecent(x, y, viewOpts));
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  return {
    topics, topicByKey, qKeys, logoChars, a, act, stoppedKeys, running, groups, live, old, loose, pins,
  };
}

export type SideTreeBase = ReturnType<typeof sideView>;

/** 轻量叠加上本机已看/同专项接管失败话题静默退场，避免点开失败话题触发整份快照 sideView 重算 */
export function applySideStoppedRetire(
  base: SideTreeBase,
  now: number,
  snapLive: boolean,
  stoppedSeen: Readonly<Record<string, string>>,
) {
  const { topics, qKeys, stoppedKeys, groups: rawGroups, loose } = base;
  const retiredStoppedKeys: Set<string> = resolveRetiredStoppedKeys(topics, stoppedKeys, stoppedSeen, { qKeys, live: snapLive });
  const alertStoppedKeys: Set<string> = activeStoppedKeys(stoppedKeys, retiredStoppedKeys);
  const viewOpts = { qKeys, stoppedKeys: alertStoppedKeys, now, live: snapLive };
  const groups: SideProject[] = retiredStoppedKeys.size === 0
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
        return retired.stopped === g.stopped ? g : { ...g, stopped: retired.stopped };
      });
  const { live, old } = retiredStoppedKeys.size === 0
    ? { live: base.live, old: base.old }
    : splitSideProjects(groups, now);
  const hot = (t: SnapshotTopic): boolean => isLiveTopic(t, alertStoppedKeys, qKeys, snapLive, retiredStoppedKeys);
  const chats: SideGroup[] = sideGroups(
    topics,
    (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).waiting,
    (t: SnapshotTopic) => alertStoppedKeys.has(t.key),
    (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).doing,
    (t: SnapshotTopic) => selectTopicSteadyAt(t, viewOpts),
  );
  const looseWaitingKeys = new Set<string>(
    loose.filter((t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).waiting).map((t: SnapshotTopic) => t.key),
  );
  const looseHot: SnapshotTopic[] = sortHotTopics(loose.filter(hot), looseWaitingKeys, alertStoppedKeys);
  const looseHotKeys = new Set<string>(looseHot.map((t: SnapshotTopic) => t.key));
  const looseWaiting: number = looseWaitingKeys.size;
  const looseStopped: number = loose.filter((t: SnapshotTopic) => alertStoppedKeys.has(t.key) && !looseWaitingKeys.has(t.key)).length;
  const looseStuck: number = loose.filter((t: SnapshotTopic) => {
    const v = selectTopicView(t, { qKeys, stoppedKeys: alertStoppedKeys, live: snapLive });
    return v.stuck && !v.waiting && !v.stopped;
  }).length;
  const looseRunning: number = loose.filter((t: SnapshotTopic) => {
    const v = selectTopicView(t, { qKeys, stoppedKeys: alertStoppedKeys, live: snapLive });
    return v.doing && !v.waiting && !v.stopped;
  }).length;
  const looseMain: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => hot(t) || !!t.number);
  const looseUnnumbered: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !hot(t) && !t.number);
  return {
    ...base,
    retiredStoppedKeys, alertStoppedKeys, groups, live, old, hot,
    looseMain, looseUnnumbered, looseHot, looseHotKeys, looseWaiting, looseStopped, looseStuck, looseRunning, chats,
  };
}

export type SideTreeView = ReturnType<typeof applySideStoppedRetire>;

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
  const rankOf = (t: SnapshotTopic): number => {
    if (opts.waitingKeys.has(t.key)) return 0;
    if (opts.stoppedKeys.has(t.key)) return 1;
    const v = selectTopicView(t, { qKeys: opts.qKeys, stoppedKeys: opts.stoppedKeys, live: opts.live });
    if (v.waiting) return 0;
    if (v.stopped || v.stuck) return 1;
    return 2;
  };
  const picked: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => opts.waitingKeys.has(t.key) || hot(t));
  picked.sort((a: SnapshotTopic, b: SnapshotTopic) => rankOf(a) - rankOf(b) || byNumberDesc(a, b));
  return picked.slice(0, limit);
}
