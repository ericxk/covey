export {
  DEFAULT_EXPANDED_CHAPTERS,
  getLiveStageMeta,
  formatDurationSeconds,
  formatRelativeTime,
  formatClockTime,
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

export {
  BRIDGE_OFFLINE_THRESHOLD_SEC,
  BRIDGE_STALE_THRESHOLD_SEC,
  DONE_PAGE_OP_VISIBLE_SEC,
  MAX_VISIBLE_DONE_PAGE_OPS,
  TURN_STEPS_RETENTION_SEC,
  describePageOp,
  describePageOpAction,
  describeTurnStatus,
  evaluateBridgeHealth,
  extractNumericJobIdFromTurn,
  getPageOpRefTimeSec,
  isTurnStepsLikelyPurged,
  selectVisiblePageOps,
} from './onlineDetail';
export type {
  BadgeTone,
  BridgeHealthEvaluation,
  PageOpView,
  TurnDisplayCategory,
  TurnDisplayStatus,
  VisiblePageOpsSelection,
} from './onlineDetail';

export {
  WorkspaceEngine,
  MockWorkspaceEngine,
  canReuseFailedAnswerOp,
  isRetryableApiErrorCode,
  isRetryableTransportError,
  shouldFetchStepsOnExpand,
} from './mockWorkspace';
export type { WorkspaceEngineOptions, WorkspaceHubClient } from './mockWorkspace';

export {
  FeatureWorkspaceProvider,
  useOptionalWorkspace,
  useOptionalWorkspaceScope,
  useWorkspace,
  useWorkspaceScope,
  useIsStopping,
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
  classifyProcessStep,
  plainStepText,
  sanitizeEmbeddedPaths,
  sanitizeStepPath,
  summarizeProcessStream,
} from './processStreamLogic';
export type {
  ProcessStepPresentation,
  ProcessStepVisualKind,
  ProcessStreamSummary,
} from './processStreamLogic';

export { FailedOpsRetryBar, PageOpsBar, BridgeStatusBanner } from './SharedBars';
export type { RetriedOpSummary } from './SharedBars';
