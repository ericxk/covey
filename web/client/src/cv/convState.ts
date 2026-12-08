/**
 * 三类房间（管家大厅、专项负责人对话、普通话题）共用的运行态、停止态与底栏按钮纯状态机。
 * 零 DOM / React 依赖，供 Conversation / ButlerPage / Composer 与单测复用，确保单屏、分屏、页头与底部按钮严格单一真相源。
 */
import type { OutboxView, SnapshotTopic, TurnView } from '@shared/api.interface';
import { isRunningTurn, resolveTopicRunning, selectTopicView, type SelectedTopicView } from './topicSelectors';
import { runningTargetJobId } from './queuedState';

export type ConversationRoomKind = 'butler' | 'lead' | 'topic';

export type RoomTurnLike = Pick<TurnView, 'role' | 'status' | 'job_id' | 'topic_key' | 'stopping'> & {
  synth?: string;
};

/** 仅保留归属当前会话主角的真实轮次，剔除大厅/专项时间线混排的其他负责人、子话题与合成行 */
export function filterOwnTurns<T extends Pick<TurnView, 'topic_key'> & { synth?: string }>(
  turns: readonly T[],
  topicKey: string,
  isRoom: boolean,
): T[] {
  if (!isRoom) return turns.slice();
  return turns.filter((t: T) => !t.synth && t.topic_key === topicKey);
}

/** 合并会话自身发件与房间发件（按 op_id 去重，保留负责人自身的 stop/switch/recover 回执） */
export function mergeRoomOutbox(
  ownOutbox: readonly OutboxView[] | undefined,
  roomOutbox: readonly OutboxView[] | undefined,
): OutboxView[] {
  const mine: readonly OutboxView[] = ownOutbox ?? [];
  const room: readonly OutboxView[] = roomOutbox ?? [];
  if (!mine.length) return room.slice();
  if (!room.length) return mine.slice();
  const seen = new Set<string>(mine.map((o: OutboxView) => o.op_id));
  return [...mine, ...room.filter((o: OutboxView) => !seen.has(o.op_id))];
}

/** 只保留属于当前会话 topicKey 的发件记录，防止大厅/专项混排 outbox 跨话题误锁停止或混显回执 */
export function filterOwnOutbox(outbox: readonly OutboxView[], topicKey: string): OutboxView[] {
  if (!topicKey) return outbox.slice();
  return outbox.filter((o: OutboxView) => !o.topic_key || o.topic_key === topicKey);
}

export interface RoomRuntimeInput {
  kind: ConversationRoomKind;
  topicKey: string;
  /** 本会话主角自己的真实轮次是否已就绪（就绪后以自身轮次为唯一真相源，不被滞后快照或混排房间轮次拖回） */
  ownTurnsReady: boolean;
  /** 已按主角隔离的自身轮次（普通话题为 tq.turns，负责人为 tq.turns，管家大厅为过滤后的管家轮次） */
  ownTurns: readonly RoomTurnLike[];
  /** 可选房间混排轮次：仅在 ownTurnsReady 尚未就绪时按 topicKey 临时查找正在运行的任务号 */
  roomTurns?: readonly RoomTurnLike[];
  topic: SnapshotTopic | undefined;
  qKeys?: ReadonlySet<string>;
  snapLive?: boolean;
  readonly?: boolean;
  canStop?: boolean;
}

export interface RoomRuntimeState {
  /** 本会话主角自身是否正在运行模型 */
  running: boolean;
  /** 本会话主角轮次中是否存在运行中轮次（用于 LivePill 判定） */
  ownHasRunningTurn: boolean;
  /** 本会话主角是否处于仅排队状态（尚未开跑） */
  queuedNow: boolean;
  /** 底部是否允许展示停止钮并触发停止 */
  stoppable: boolean;
  /** 本会话主角当前运行中的任务号；未运行或已确认结束时恒为空串 */
  liveJobId: string;
  /** 停止按钮非“正在停”状态下的明确悬停说明 */
  stopIdleTitle: string;
}

const STOP_IDLE_TITLE: Record<ConversationRoomKind, string> = {
  butler: '停止管家当前任务',
  lead: '停止负责人当前任务',
  topic: '停止当前任务',
};

/** 统一解析三类房间的运行态、排队态、可停止态与精准停止目标任务号 */
export function resolveRoomRuntimeState(input: RoomRuntimeInput): RoomRuntimeState {
  const { kind, topicKey, ownTurnsReady, ownTurns, roomTurns, topic, qKeys, snapLive, readonly = false, canStop = true } = input;
  const scopedOwn: readonly RoomTurnLike[] = kind === 'topic'
    ? ownTurns
    : filterOwnTurns(ownTurns, topicKey, true);
  const fallbackScoped: readonly RoomTurnLike[] = ownTurnsReady
    ? scopedOwn
    : roomTurns
      ? filterOwnTurns(roomTurns, topicKey, true)
      : scopedOwn;

  const topicView: SelectedTopicView | null = topic
    ? selectTopicView(topic, { qKeys, live: snapLive })
    : null;
  const queuedNow: boolean = Boolean(topicView?.queued);
  const rawRunning: boolean = resolveTopicRunning({
    turnsReady: ownTurnsReady,
    turns: scopedOwn,
    topicKey: kind === 'topic' ? undefined : topicKey,
    snapTopic: topic,
    qKeys,
  });
  // 首帧轮次尚未就绪且快照明确处于“排队”时，归入 queuedNow 而非 running，避免误触发插话目标号或运行胶囊
  const running: boolean = !ownTurnsReady && queuedNow ? false : rawRunning;
  const ownHasRunningTurn: boolean = fallbackScoped.some(
    (t: RoomTurnLike) => isRunningTurn(t) && (!t.topic_key || t.topic_key === topicKey),
  );
  const stoppable: boolean = (running || queuedNow) && !readonly && canStop;
  const liveJobId: string = running
    ? runningTargetJobId(ownTurnsReady ? scopedOwn : fallbackScoped, topicKey)
    : '';

  return {
    running,
    ownHasRunningTurn,
    queuedNow,
    stoppable,
    liveJobId,
    stopIdleTitle: STOP_IDLE_TITLE[kind],
  };
}

export interface ComposerSendModeInput {
  hasStop: boolean;
  stopping: boolean;
  hasDraft: boolean;
  hasCustomSubmit: boolean;
  canSubmit: boolean;
  fresh: boolean;
  queueSend: boolean;
  queueAction: boolean;
  autoQueue: boolean;
  /** 本次直接回车/点击发送是否真的作为“补充到当前轮”送往当前会话（大厅与协作路由恒为 false） */
  steerOnSend: boolean;
  canStopAndRecall: boolean;
  hasStopAndRecall: boolean;
}

export interface ComposerSendMode {
  showSend: boolean;
  showQueueBtn: boolean;
  showStopRecall: boolean;
  /** 桌面与手机统一口径：是否以排队样式/投递发出（仅当允许 queueSend 时 stopping 才转排队） */
  sendAsQueue: boolean;
  /** 主发送按钮的语义分类：排到下一轮 / 补充到当前轮 / 常规发送 */
  sendActionKind: 'queue' | 'steer' | 'normal';
}

/** 统一桌面端与手机端 Composer 右侧按钮组的可见性、排队切换与语义分类 */
export function resolveComposerSendMode(input: ComposerSendModeInput): ComposerSendMode {
  const showSend: boolean = !input.hasStop || input.hasDraft || Boolean(input.hasCustomSubmit && input.canSubmit);
  const showQueueBtn: boolean = input.queueAction && !input.fresh && !input.hasCustomSubmit && input.hasDraft;
  const showStopRecall: boolean = Boolean(
    input.hasStop
    && !input.stopping
    && !input.hasDraft
    && input.canStopAndRecall
    && input.hasStopAndRecall
    && !input.fresh
    && !input.hasCustomSubmit,
  );
  const sendAsQueue: boolean = !input.fresh && !input.hasCustomSubmit && (input.autoQueue || (input.stopping && input.queueSend));
  const sendActionKind: ComposerSendMode['sendActionKind'] = sendAsQueue
    ? 'queue'
    : !input.fresh && !input.hasCustomSubmit && input.steerOnSend
      ? 'steer'
      : 'normal';

  return {
    showSend,
    showQueueBtn,
    showStopRecall,
    sendAsQueue,
    sendActionKind,
  };
}
