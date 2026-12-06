/**
 * 全站唯一的话题与专项视图选择器（看板、侧栏、专项页、话题列表、⌘K、搜索页、简报、报告统一从这里取态）：
 * - 底层直读 Bridge 派生的 topic.view（无 view 的旧快照由 shared/topicView.ts 按完全一致的四项口径回退）；
 * - 统一叠加实时 open 问题与冷启离线快照保护（live=false 时不误报卡住）；
 * - 所有视图层文件不得绕过本选择器直接比较 topic.state / topic.status / topic.unseen / project.status。
 */
import type {
  QuestionView,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
  TopicViewGroup,
  TurnView,
} from '@shared/api.interface';
import {
  isAnsweredQuestion,
  isDoneTurn,
  isEndedTurn,
  isFailedTurn,
  isHeldQuestion,
  isManualStoppedTurn,
  isOpenQuestion,
  isRunningTurnStatus,
  isStuckTurn,
  isWaitingTurn,
  resolveProjectStatus,
  resolveTopicView,
  type DerivedTopicView,
  type ResolvedProjectStatus,
  type TopicViewInput,
} from '@shared/topicView';
import { STATES, type ToneKey } from './look.gen';
import { byNumberDesc, byRecent } from './lib';

export {
  isAnsweredQuestion,
  isDoneTurn,
  isEndedTurn,
  isFailedTurn,
  isHeldQuestion,
  isManualStoppedTurn,
  isOpenQuestion,
  isRunningTurnStatus,
  isRunningTurnStatus as isRunningTurn,
  isStuckTurn,
  isWaitingTurn,
  type ResolvedProjectStatus,
};

export interface TopicSelectOptions {
  /** 当前仍开着的问题所属话题集合（openQuestionKeys(snap)） */
  qKeys?: ReadonlySet<string>;
  /** 明确停住且压在要你处理上的话题集合（可选；传入时直接采信） */
  stoppedKeys?: ReadonlySet<string>;
  /** 无 board 旧数据判停住窗用的当前时刻（秒） */
  now?: number;
  /** 线上实时快照是否已到达；false 时 stuck 临时折为 running，避免冷启缓存误报卡住 */
  live?: boolean;
}

export interface SelectedTopicView {
  tone: ToneKey;
  rawTone: ToneKey;
  word: string;
  group: TopicViewGroup;
  pressing: boolean;
  live: boolean;
  waiting: boolean;
  stopped: boolean;
  stuck: boolean;
  /** 是否计入「在做」（含 running、queued，以及缓存态下的 stuck 和负责人在跑/排队） */
  doing: boolean;
  queued: boolean;
  /** 是否属于「有结果没看」：仅正常做完未读，停住且未读恒为 false */
  unreadResult: boolean;
  cancelled: boolean;
  finished: boolean;
  sortKey: number;
}

/** 唯一 open 问题集合提取口（过滤掉 answered / closed / held） */
export function openQuestionKeys(snap: Pick<SnapshotResponse, 'questions'> | null | undefined): Set<string> {
  const keys = new Set<string>();
  for (const q of snap?.questions ?? []) {
    if (isOpenQuestion(q)) keys.add(q.topic_key);
  }
  return keys;
}

/** 唯一 open 问题映射提取口 */
export function openQuestionMap(snap: Pick<SnapshotResponse, 'questions'> | null | undefined): Map<string, QuestionView> {
  const by = new Map<string, QuestionView>();
  for (const q of snap?.questions ?? []) {
    if (isOpenQuestion(q)) by.set(q.topic_key, q);
  }
  return by;
}

/** 解析单条话题的统一视图（全站唯一读口） */
export function selectTopicView(t: TopicViewInput, opts: TopicSelectOptions = {}): SelectedTopicView {
  const hasOpen: boolean = Boolean(t.key && opts.qKeys?.has(t.key));
  const resolved: DerivedTopicView = resolveTopicView(t, {
    hasOpenQuestion: hasOpen,
    now: opts.now,
    live: opts.live,
  });
  let tone: ToneKey = resolved.tone as ToneKey;
  let group: TopicViewGroup = resolved.group;
  let pressing: boolean = resolved.pressing;
  let live: boolean = resolved.live;
  if (opts.stoppedKeys && t.key && opts.stoppedKeys.has(t.key) && tone !== 'waiting') {
    tone = 'stopped';
    group = 'act';
    pressing = true;
    live = true;
  }
  const waiting: boolean = tone === 'waiting';
  const stopped: boolean = tone === 'stopped' && group === 'act';
  const stuck: boolean = tone === 'stuck' && group === 'act';
  const doing: boolean = group === 'running';
  const queued: boolean = tone === 'queued';
  const unreadResult: boolean = resolved.unread_result && !waiting && !stopped && !stuck && !doing;
  return {
    tone,
    rawTone: resolved.raw_tone as ToneKey,
    word: STATES[tone].word,
    group,
    pressing,
    live,
    waiting,
    stopped,
    stuck,
    doing,
    queued,
    unreadResult,
    cancelled: tone === 'cancelled',
    finished: tone === 'done' || tone === 'result',
    sortKey: resolved.sort_key,
  };
}

/** 解析专项自身状态（替代各视图直接枚举中文 status） */
export function selectProjectStatus(p: Pick<SnapshotProject, 'status'> & { status_reason?: string }): ResolvedProjectStatus {
  return resolveProjectStatus(p);
}

/** 专项负责人或管家的活跃态（等待、在做含排队、活跃、展示态）。
 *  负责人等你时专项照样在推进：waiting 和 running 同时为真，既算要你处理也算在做（docs/web.md「统一派生视图」）；管家等你只算 waiting */
export interface RoleActivity {
  waiting: boolean;
  running: boolean;
  live: boolean;
  tone: ToneKey;
  word: string;
}

export function selectRoleActivity(
  roleTopic: SnapshotTopic | undefined,
  opts: TopicSelectOptions = {},
): RoleActivity {
  if (!roleTopic) {
    return { waiting: false, running: false, live: false, tone: 'idle', word: STATES.idle.word };
  }
  const v: SelectedTopicView = selectTopicView(roleTopic, opts);
  const waiting: boolean = v.waiting;
  const running: boolean = isLeadTopic(roleTopic) ? waiting || v.doing : !waiting && v.doing;
  return {
    waiting,
    running,
    live: waiting || running,
    tone: v.tone,
    word: v.word,
  };
}

/** 全站「在做」列表：含普通话题（running / queued / 缓存态 stuck）以及在跑、排队或等你的专项负责人；排除管家、停住和等你的普通话题 */
export function selectRunningTopics(
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  opts: TopicSelectOptions = {},
): SnapshotTopic[] {
  const qKeys: ReadonlySet<string> = opts.qKeys ?? openQuestionKeys(snap);
  const merged: TopicSelectOptions = { ...opts, qKeys };
  const list: SnapshotTopic[] = [];
  for (const t of snap.topics) {
    if (t.kind === 'butler') continue;
    const v: SelectedTopicView = selectTopicView(t, merged);
    if (v.stopped) continue;
    if (v.waiting ? isLeadTopic(t) : v.doing) list.push(t);
  }
  return list.sort((a: SnapshotTopic, b: SnapshotTopic) => {
    const ka: number = a.kind === 'lead' ? 1 : 0;
    const kb: number = b.kind === 'lead' ? 1 : 0;
    if (ka !== kb) return ka - kb;
    return byNumberDesc(a, b);
  });
}

/** 全站「有结果没看」列表：仅正常做完且未读的普通话题，失败或停住且未读绝不进入 */
export function selectUnreadResults(
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  opts: TopicSelectOptions = {},
): SnapshotTopic[] {
  const qKeys: ReadonlySet<string> = opts.qKeys ?? openQuestionKeys(snap);
  const merged: TopicSelectOptions = { ...opts, qKeys };
  return snap.topics
    .filter((t: SnapshotTopic) => t.kind === 'topic' && selectTopicView(t, merged).unreadResult)
    .sort(byRecent);
}

/** 单个话题在列表中的活跃判定（等你、停住了、可能卡住、在做含排队、有结果未读；排除已撤出看板的旧停住） */
export function selectIsLiveTopic(t: SnapshotTopic, opts: TopicSelectOptions = {}): boolean {
  return selectTopicView(t, opts).live;
}

/** 稳定的活跃时间：在做（含排队与卡住）优先取本轮开始时间，避免同步期间反复跳位 */
export function selectTopicActivityAt(t: SnapshotTopic, opts: TopicSelectOptions = {}): number {
  const v: SelectedTopicView = selectTopicView(t, opts);
  if (v.doing || v.stuck) {
    const started: number | null | undefined = t.running?.started_at;
    if (typeof started === 'number' && Number.isFinite(started) && started > 0) return started;
  }
  return t.updated_at;
}

/** 判断某条最新轮是否处于运行中或手动停止，用于避免把半截话或手动停止话当成最终结论 */
export function selectLatestIsFinal(t: Pick<SnapshotTopic, 'latest_role' | 'latest_status'>): boolean {
  if (t.latest_role === 'owner') return false;
  if (t.latest_status === 'running') return false;
  if (isManualStoppedTurn(t.latest_status)) return false;
  return true;
}

/** 检查表/动作外层的状态判断（供简报复用） */
export const isDroppedAction = (a: { state?: string }): boolean => a.state === 'dropped';
export const isOpenProposal = (p: { state?: string }): boolean => p.state === 'open';
export const isActiveChecklist = (it: { state?: string }): boolean => it.state !== 'dropped';
export const isDoneChecklist = (it: { state?: string }): boolean => it.state === 'done';
export const isBlockedChecklist = (it: { state?: string }): boolean => it.state === 'blocked';
export const isDroppedChecklist = (it: { state?: string }): boolean => it.state === 'dropped';

/** 话题/轮次角色判断（统一收口，视图层不再直接比对 .kind === 'lead'） */
export const isLeadTopic = (t: { kind?: string } | null | undefined): boolean => t?.kind === 'lead';
export const isButlerTopic = (t: { kind?: string } | null | undefined): boolean => t?.kind === 'butler';
export const isOrdinaryTopic = (t: { kind?: string } | null | undefined): boolean => !t?.kind || t.kind === 'topic';

/** 发件箱操作回执状态判断（区分于话题/问题 state） */
export const isOutboxDone = (o: { state?: string } | null | undefined): boolean => o?.state === 'done';
export const isOutboxFailed = (o: { state?: string } | null | undefined): boolean => o?.state === 'failed';

/** 停住的话题是否仍在看板上要你处理（优先读 Bridge 派生 view，无 view 或滞后快照回退 board） */
export function selectStopPressing(t: TopicViewInput | null | undefined): boolean {
  if (!t) return true;
  if (t.view && (t.view.tone === 'stopped' || t.view.raw_tone === 'stopped')) {
    return t.view.pressing;
  }
  return typeof t.board === 'string' ? t.board === 'stopped' : true;
}

/** 话题页运行态单一判定：轮次就绪后一律以 turns 中的真实运行轮为准；首帧轮次未到时回退 selectTopicView */
export function resolveTopicRunning(opts: {
  turnsReady: boolean;
  turns: readonly Pick<TurnView, 'role' | 'status' | 'topic_key'>[];
  topicKey?: string;
  snapTopic?: TopicViewInput;
  qKeys?: ReadonlySet<string>;
}): boolean {
  if (opts.turnsReady) {
    return opts.turns.some(
      (t) => isRunningTurnStatus(t) && (!opts.topicKey || !t.topic_key || t.topic_key === opts.topicKey),
    );
  }
  if (!opts.snapTopic) return false;
  const v: SelectedTopicView = selectTopicView(opts.snapTopic, { qKeys: opts.qKeys });
  return v.doing || v.stuck;
}

/** 话题页头状态胶囊色调：基于统一选择器并结合 turns 真实运行态收敛，不再直接读原料 tone/unseen/board */
export function resolveTopicHeadTone(opts: {
  topic: TopicViewInput;
  baseTone?: ToneKey;
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  pressing?: boolean;
  lastStatus?: string;
  snapLive: boolean;
  qKeys?: ReadonlySet<string>;
}): ToneKey {
  const view: SelectedTopicView = selectTopicView(opts.topic, { qKeys: opts.qKeys, live: opts.snapLive });
  const baseTone: ToneKey = opts.baseTone ?? view.tone;
  const pressing: boolean = opts.pressing ?? selectStopPressing(opts.topic);
  const baseLiveRun: boolean = baseTone === 'running' || baseTone === 'stuck';
  if (opts.turnsReady && opts.running && !baseLiveRun) {
    return 'running';
  }
  if (opts.turnsReady && !opts.running && baseLiveRun) {
    if (opts.failed) return pressing ? 'stopped' : 'cancelled';
    if (isManualStoppedTurn(opts.lastStatus)) return 'cancelled';
    if (isWaitingTurn(opts.lastStatus)) return 'waiting';
    if (isDoneTurn(opts.lastStatus)) return view.unreadResult || opts.topic.unseen === true ? 'result' : 'done';
    return 'idle';
  }
  const resolved: ToneKey = opts.failed && !opts.running && !view.waiting
    ? (pressing ? 'stopped' : 'cancelled')
    : baseTone;
  return !opts.snapLive && resolved === 'stuck' ? 'running' : resolved;
}
