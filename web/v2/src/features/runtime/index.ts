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

export {
  createDemoBootstrapPayload,
  createEmptySeedBundle,
  createInitialMockSeeds,
} from './mockSeeds';
export {
  MockWorkspaceEngine,
  MAX_ACTIVE_PROJECTS,
  BUTLER_TRACK_RESUMABLE_SEC,
  mapGroupColorToAvatarName,
} from './mockWorkspace';
export type {
  LaunchPreselectConfig,
  MockWorkspaceOptions,
  RecoverAction,
} from './mockWorkspace';

export {
  FeatureWorkspaceProvider,
  useWorkspace,
  useNewTopicDialogActions,
  useNewTopicDialogState,
  useWorkspaceScope,
  useIsStopping,
  useWorkspaceVersion,
} from './WorkspaceContext';

export { useSharedSecondClock } from './clock';
export {
  TOPIC_STATUS_DOT,
  getTopicStatusDotClass,
  isButlerTopicId,
  isTopicClosed,
  isTopicInDeskView,
  parsePositiveJobId,
  isImeKeyEvent,
  useImeGuard,
  useTopicCustodyToggle,
} from './sharedHelpers';
export {
  useEntitiesByIds,
  useTopicDesksByIds,
  useTopicTurnIds,
  useTopicTurns,
} from './storeHooks';

export { ProcessCard } from './ProcessCard';
export type { ProcessCardProps } from './ProcessCard';

export {
  FailoverBar,
  FailedOpsRetryBar,
  ModelConfigBar,
  SessionChip,
  NewTopicButton,
  NewTopicDialog,
} from './SharedBars';

export { SessionRuntimeDrawer } from './SessionRuntimeDrawer';
export { TopicContextDrawer } from './TopicContextDrawer';
export { RightRailFeaturePortal } from './RightRailFeaturePortal';
