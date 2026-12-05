/** 侧栏与移动端专项卡统一的分组话题折叠纯函数（管家、全部专项与群聊共用同一套规则）：
 *  - 活的话题（等你、停住了、可能卡住、在做、有结果未读）始终全露、绝不截断；
 *  - 当前打开的话题保底外露，不占默认名额；
 *  - 已读完结的话题默认留最近 GROUP_CALM_DEFAULT 条并视觉微弱退让，余量收进「更早的 N 个」原地按 GROUP_EXPAND_STEP 步进展开（无硬上限）；
 *  - 绝不折 1 条：折起前若只多出 1 条直接全露，不出现「更早的 1 个」。 */
import type { SnapshotTopic } from '@shared/api.interface';
import { byNumberDesc } from './lib';
import { selectIsLiveTopic, selectRoleActivity, selectTopicView } from './topicSelectors';

/** 每个分组默认外露的近期已读完结话题条数 */
export const GROUP_CALM_DEFAULT = 3;
/** 原地渐进展开步长（无硬上限） */
export const GROUP_EXPAND_STEP = 25;

export interface GroupTopicsSelection {
  shown: SnapshotTopic[];
  /** 原地展开多出来的更早片段第一条的 key（未展开时为 null） */
  expandedDividerKey: string | null;
  /** 原地展开多露出的更早条数 */
  expandedCount: number;
  /** 仍折在「更早」里的条数（非 0 时一定 >= 2） */
  hiddenCount: number;
  /** 仅活跃模式下被隐藏的已读完结条数 */
  hiddenCalmCount: number;
  /** 是否处于原地展开状态 */
  isExpanded: boolean;
  /** 下一次点击展开应传入的 extraShown 值 */
  nextExtra: number;
  /** 下一次点击实际会新露出的条数 */
  nextStepCount: number;
}

export interface SelectGroupTopicsInput {
  ordered: readonly SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  activeKey?: string;
  extraShown?: number;
  activeOnly?: boolean;
  calmDefault?: number;
  expandStep?: number;
}

/** 判定话题是否属于「活的」：等你、停住了、可能卡住、在做（含排队），或有结果未读（排除失败停住且未读） */
export function isLiveTopic(
  t: SnapshotTopic,
  stoppedKeys: ReadonlySet<string>,
  qKeys: ReadonlySet<string>,
  live = true,
): boolean {
  return selectIsLiveTopic(t, { stoppedKeys, qKeys, live });
}

/** 判定专项负责人（kind === 'lead'）是否处于待答或运行中（含排队），口径与看板和手机端一致 */
export function leadActivity(
  lead: SnapshotTopic | undefined,
  qKeys: ReadonlySet<string>,
  live = true,
): { waiting: boolean; running: boolean; live: boolean } {
  const role = selectRoleActivity(lead, { qKeys, live });
  return { waiting: role.waiting, running: role.running, live: role.live };
}

/** 专项分组活跃计数：合并子话题与有待答/运行中/排队的专项负责人，统一走 topicSelectors；
 *  普通话题的「可能卡住（stuck）」独立计入 stuck（属要你处理，不混入 running），与服务端 countProjectTopics 及 asks.stuck 口径一致。 */
export function projectGroupCounts(
  own: readonly SnapshotTopic[],
  lead: SnapshotTopic | undefined,
  stoppedKeys: ReadonlySet<string>,
  qKeys: ReadonlySet<string>,
  live = true,
): { waiting: number; stopped: number; stuck: number; running: number; leadWaiting: boolean; leadRunning: boolean; leadLive: boolean } {
  const la = leadActivity(lead, qKeys, live);
  let topicWaiting = 0;
  let topicStopped = 0;
  let topicStuck = 0;
  let topicRunning = 0;
  for (const t of own) {
    const v = selectTopicView(t, { stoppedKeys, qKeys, live });
    if (v.waiting) topicWaiting += 1;
    else if (v.stopped) topicStopped += 1;
    else if (v.stuck) topicStuck += 1;
    else if (v.doing) topicRunning += 1;
  }
  return {
    waiting: topicWaiting + (la.waiting ? 1 : 0),
    stopped: topicStopped,
    stuck: topicStuck,
    running: topicRunning + (la.running ? 1 : 0),
    leadWaiting: la.waiting,
    leadRunning: la.running,
    leadLive: la.live,
  };
}

/** 桌面侧栏当前作用域下「只看活跃 N」计数：纳入有待答或运行中的专项负责人（kind === 'lead'） */
export function countScopeLive(input: {
  scope: string;
  looseLive: number;
  allTopicLive: number;
  projects: readonly { key: string; topicLive: number; leadLive: boolean }[];
}): number {
  if (input.scope === 'butler') return input.looseLive;
  if (input.scope !== 'all') {
    const found = input.projects.find((p) => p.key === input.scope);
    return found ? found.topicLive + (found.leadLive ? 1 : 0) : 0;
  }
  const leadLiveCount: number = input.projects.reduce((sum: number, p) => sum + (p.leadLive ? 1 : 0), 0);
  return input.allTopicLive + leadLiveCount;
}

/** 活的话题按紧急度排序：等你 > 停住了 > 在做（含排队）> 有结果未读，同档按 T 号倒序 */
export function sortHotTopics(
  topics: readonly SnapshotTopic[],
  waitingKeys: ReadonlySet<string>,
  stoppedKeys: ReadonlySet<string>,
): SnapshotTopic[] {
  const rank = (t: SnapshotTopic): number => {
    if (waitingKeys.has(t.key)) return 0;
    if (stoppedKeys.has(t.key)) return 1;
    const v = selectTopicView(t, { qKeys: waitingKeys, stoppedKeys });
    if (v.doing || v.stuck) return 2;
    return 3;
  };
  return [...topics].sort((a: SnapshotTopic, b: SnapshotTopic) => rank(a) - rank(b) || byNumberDesc(a, b));
}

/** 从已排好序的分组话题里选出应画条目与原地展开状态（管家、全部专项、群聊共用） */
export function selectGroupTopics(input: SelectGroupTopicsInput): GroupTopicsSelection {
  const { ordered, hotKeys } = input;
  const activeKey: string = input.activeKey ?? '';
  const activeOnly: boolean = Boolean(input.activeOnly);
  const calmDefault: number = Math.max(0, input.calmDefault ?? GROUP_CALM_DEFAULT);
  const expandStep: number = Math.max(1, input.expandStep ?? GROUP_EXPAND_STEP);
  const extra: number = Math.max(0, input.extraShown ?? 0);

  if (activeOnly) {
    const shown: SnapshotTopic[] = ordered.filter(
      (t: SnapshotTopic) => hotKeys.has(t.key) || (activeKey !== '' && t.key === activeKey),
    );
    return {
      shown,
      expandedDividerKey: null,
      expandedCount: 0,
      hiddenCount: 0,
      hiddenCalmCount: Math.max(0, ordered.length - shown.length),
      isExpanded: false,
      nextExtra: 0,
      nextStepCount: 0,
    };
  }

  const calmList: SnapshotTopic[] = ordered.filter((t: SnapshotTopic) => !hotKeys.has(t.key));
  const activeCalmIdx: number = activeKey ? calmList.findIndex((t: SnapshotTopic) => t.key === activeKey) : -1;

  // 先算默认折叠态下实际会露出多少条已完结话题（含「绝不折 1 条」吸收）
  let baseSeq: number = Math.min(calmList.length, calmDefault);
  const baseActiveTail: boolean = activeCalmIdx >= baseSeq;
  if (calmList.length - baseSeq - (baseActiveTail ? 1 : 0) === 1) {
    baseSeq = calmList.length;
  }

  // 再算叠加上 extra 后的目标已完结条数（同样遵守「绝不折 1 条」）
  let seqQuota: number = Math.min(calmList.length, Math.max(baseSeq, calmDefault + extra));
  const activeTail: boolean = activeCalmIdx >= seqQuota;
  if (calmList.length - seqQuota - (activeTail ? 1 : 0) === 1) {
    seqQuota = calmList.length;
  }

  const basePicked = new Set<string>();
  for (const t of ordered) {
    if (hotKeys.has(t.key)) basePicked.add(t.key);
  }
  for (let i = 0; i < baseSeq; i += 1) {
    basePicked.add(calmList[i].key);
  }
  if (activeKey && ordered.some((t: SnapshotTopic) => t.key === activeKey)) {
    basePicked.add(activeKey);
  }

  const picked = new Set<string>(basePicked);
  for (let i = baseSeq; i < seqQuota; i += 1) {
    picked.add(calmList[i].key);
  }

  const shown: SnapshotTopic[] = ordered.filter((t: SnapshotTopic) => picked.has(t.key));
  const hiddenCount: number = Math.max(0, ordered.length - shown.length);
  const firstNew: SnapshotTopic | undefined = extra > 0
    ? shown.find((t: SnapshotTopic) => !basePicked.has(t.key))
    : undefined;
  const expandedCount: number = extra > 0 ? Math.max(0, shown.length - basePicked.size) : 0;
  const isExpanded: boolean = expandedCount > 0;
  const expandedDividerKey: string | null = isExpanded ? (firstNew?.key ?? null) : null;

  let nextExtra: number = extra;
  let nextStepCount = 0;
  if (hiddenCount > 0) {
    if (hiddenCount <= expandStep + 1) {
      nextStepCount = hiddenCount;
      nextExtra = extra + hiddenCount;
    } else {
      nextStepCount = expandStep;
      nextExtra = extra + expandStep;
    }
  }

  return {
    shown,
    expandedDividerKey,
    expandedCount,
    hiddenCount,
    hiddenCalmCount: 0,
    isExpanded,
    nextExtra,
    nextStepCount,
  };
}
