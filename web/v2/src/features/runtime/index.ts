export {
  DEFAULT_EXPANDED_CHAPTERS,
  getLiveStageMeta,
  formatDurationSeconds,
  formatRelativeTime,
  computeLiveSilence,
  groupStepsIntoChapters,
  splitRecentChapters,
} from './liveStages';
export type {
  ExtendedLiveStage,
  LiveStageMeta,
  LiveSilenceInfo,
  ProcessChapter,
} from './liveStages';

export type {
  ReplyQuoteInfo,
  TurnRunMetrics,
  ConversationTurnDetail,
  QuestionOptionItem,
  QuestionDecisionPack,
  QuestionInlineContext,
  QuestionDetail,
  BriefActionStatus,
  ProjectBriefAction,
  ProjectDeliverableCard,
  ProjectDispatchItem,
  ProjectDetail,
  ButlerTrackInfo,
  ButlerQueuedBubble,
  PendingBranchNote,
  BranchSessionDetail,
  SessionFailoverInfo,
  SessionHealthInfo,
  WatcherItem,
  TopicCheckpointStep,
  TopicExtraDetail,
} from './types';

export { createDemoBootstrapPayload, createInitialMockSeeds } from './mockSeeds';
export { MockWorkspaceEngine, MAX_ACTIVE_PROJECTS } from './mockWorkspace';
export type { MockWorkspaceOptions } from './mockWorkspace';

export {
  FeatureWorkspaceProvider,
  useWorkspace,
  useWorkspaceVersion,
} from './WorkspaceContext';

export { ProcessCard } from './ProcessCard';
export type { ProcessCardProps } from './ProcessCard';

export {
  FailoverBar,
  ModelConfigBar,
  SessionChip,
  NewTopicButton,
  NewTopicDialog,
} from './SharedBars';

export { SessionRuntimeDrawer } from './SessionRuntimeDrawer';
export { TopicContextDrawer } from './TopicContextDrawer';
export { RightRailFeaturePortal } from './RightRailFeaturePortal';
