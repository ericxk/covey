/**
 * 业务视图共享数据模型：
 * 补充对话流、5 级问题卡出处、专项简报与交付、管家同时在做的事与排队气泡、共创分屏与会话健康指标。
 */
import type { TurnLiveState, TurnStepEntity } from '@v2/shared';
import type { QuestionSourceTopic } from '../links/topicRef';

export interface ReplyQuoteInfo {
  speaker: 'owner' | 'wake' | 'lead' | 'butler';
  timeLabel: string;
  excerpt?: string;
}

export interface TurnRunMetrics {
  modelLabel: string;
  elapsedSec: number;
  inputTokens?: number;
  outputTokens?: number;
  cacheHitPct?: number;
  speedTokPerSec?: number;
  memoryNotes?: readonly string[];
}

export interface ConversationTurnDetail {
  id: string;
  jobKey: string;
  jobId: string;
  topicId: string;
  role: 'owner' | 'agent' | 'dispatch';
  track: number;
  trackLabel?: string;
  status: 'running' | 'queued' | 'done' | 'stopped' | 'cancelled' | 'waiting' | 'stuck';
  isWakeTurn?: boolean;
  wakeTitle?: string;
  failureReason?: string;
  replyQuote?: ReplyQuoteInfo;
  text: string;
  createdAt: number;
  startedAt: number;
  liveState?: (TurnLiveState & { last_activity_at?: number; last_activity?: string }) | null;
  steps?: readonly TurnStepEntity[];
  metrics?: TurnRunMetrics;
  dispatchTargetNumber?: number;
}

export interface QuestionOptionItem {
  id: string;
  label: string;
  recommended?: boolean;
  costIfNot?: string;
  description?: string;
}

export interface QuestionDecisionPack {
  background?: string;
  evidence?: string;
  cost?: string;
  planTitle?: string;
  planUrl?: string;
}

export interface QuestionInlineContext {
  custody: 'owner' | 'lead';
  topicId: string;
  topicNumber: number;
  topicTitle: string;
  topicGist?: string;
  prevSummary?: string;
  escalationWhy?: string;
}

export interface QuestionDetail {
  id: string;
  token: string;
  topicId: string;
  projectId: string | null;
  askerRole: 'lead' | 'topic' | 'butler';
  highRisk: boolean;
  title: string;
  /** 提交 payload.answers 时对应的后端子题键（优先 subQ.id -> subQ.question -> subQ.header -> title）。 */
  subQuestionKey?: string;
  summary?: string;
  sources: readonly QuestionSourceTopic[];
  sourcesOmitted: number;
  sourceLabel: '说明来自' | '依据来源';
  inlineContext?: QuestionInlineContext;
  decisionPack?: QuestionDecisionPack;
  options: readonly QuestionOptionItem[];
  answeredOptionId?: string;
  answeredNote?: string;
  answeredAt?: number;
}

export type BriefActionStatus = '等你' | '在做' | '做完' | '待核对' | '将要做' | '不做了';

export interface ProjectBriefAction {
  id: string;
  title: string;
  status: BriefActionStatus;
  topicNumbers: readonly number[];
  summary: string;
}

export interface ProjectDeliverableCard {
  id: string;
  topicId: string;
  topicNumber: number;
  topicTitle: string;
  custody: 'owner' | 'lead';
  statusTag: string;
  updatedAt: number;
  body: string;
}

export interface ProjectDispatchItem {
  id: string;
  topicNumber: number;
  topicId?: string;
  summary: string;
  timeLabel: string;
}

export interface ProjectDetail {
  projectId: string;
  leadTopicId?: string | null;
  avatarColor: string;
  avatarIcon: string;
  background: string;
  goal: string;
  doneGoals: number;
  totalGoals: number;
  actions: readonly ProjectBriefAction[];
  railTopicNumbers: readonly {
    number: number;
    topicId?: string;
    shortTitle: string;
    tag: string;
  }[];
  deliverables: readonly ProjectDeliverableCard[];
  dispatchCluster: readonly ProjectDispatchItem[];
  autoHandledNotes: readonly { id: string; topicNumber: number; text: string; timeLabel: string }[];
  tokenBreakdown: readonly {
    topicNumber: number;
    title: string;
    tone: 'waiting' | 'running' | 'done' | 'stopped';
    tokensLabel: string;
  }[];
}

export interface ButlerTrackInfo {
  track: number;
  trackSeq: number;
  jobId: string;
  jobKey: string;
  label: string;
  summary: string;
  status: 'running' | 'resumable' | 'stopped';
  startedAt: number;
  resumableUntil?: number;
  turnId: string;
  liveState: TurnLiveState & { last_activity_at?: number; last_activity?: string };
}

export interface ButlerQueuedBubble {
  id: string;
  jobId: string;
  order: number;
  text: string;
  createdAt: number;
  rev?: number;
}

export interface PendingBranchNote {
  id: string;
  kind: 'merge' | 'discard_reason';
  sourceTopicId: string;
  sourceNumber: number | null;
  sourceTitle: string;
  preview: string;
  text: string;
  at: number;
}

export interface BranchSessionDetail {
  id: string;
  originTopicId: string;
  originNumber: number | null;
  originTitle: string;
  state: 'exploring' | 'merged' | 'discarded';
  quiet: true;
  /** 是否已在服务端完成真实 launch 创建（在线模式未创建前首条消息走 launch）。 */
  persisted?: boolean;
  excerpt: string;
  createdAt: number;
  updatedAt: number;
  mergedAt?: number;
  mergeMode?: 'next_turn' | 'immediate';
  discardReason?: string;
  turns: readonly ConversationTurnDetail[];
}

export interface SessionFailoverInfo {
  active: boolean;
  scope: string;
  fromModel: string;
  fromModelKey?: string;
  fromEffort?: string;
  toModel: string;
  reason: string;
}

export interface SessionHealthInfo {
  contextPct: number;
  usedTokensLabel: string;
  maxTokensLabel: string;
  cacheHitPct: number;
  speedTokPerSec: number;
  durationLabel: string;
  harness: string;
  provider: string;
  model: string;
  thinking: string;
  compactThreshold?: string;
  configScope: 'global' | 'follow_global' | 'project_override' | 'topic_override';
  runMode?: string;
  failover?: SessionFailoverInfo;
}

export interface WatcherItem {
  id: string;
  kind: 'bg' | 'revisit' | 'schedule';
  topicId?: string | null;
  bgId?: string;
  setAt?: number;
  title: string;
  statusText: string;
  scheduleHint?: string;
  canStop?: boolean;
  rev?: number;
}

export interface TopicCheckpointStep {
  title: string;
  status: 'done' | 'doing' | 'todo';
}

export interface TopicExtraDetail {
  topicId: string;
  canBranch: boolean;
  readonlyReason?: string;
  deskClosedBy?: 'owner' | 'auto';
  idleSinceSec?: number;
  steps: readonly TopicCheckpointStep[];
  pendingBranchNotes: readonly PendingBranchNote[];
  branchedFrom?: {
    topicId: string;
    number: number | null;
    title: string;
    branchId: string;
  };
}
