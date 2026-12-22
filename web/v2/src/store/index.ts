export { EntityStore } from './entityStore';
export type { StoreListener } from './entityStore';

export {
  deriveOptimisticPatch,
  executeOptimisticOp,
  OptimisticOpsManager,
  retryOptimisticOp,
} from './optimisticOps';
export type {
  InflightOpRecord,
  InflightStatus,
  OptimisticPatch,
  OptimisticStoreTarget,
  ReconcileOptions,
  ReconcileResult,
} from './optimisticOps';

export {
  buildAccountIndices,
  buildAllIndices,
  buildPageOpIndices,
  buildProjectIndices,
  buildQuestionIndices,
  buildTimerIndices,
  buildTopicIndices,
  buildTurnIndices,
  compareTurnsChronological,
  computeTopicTone,
  isQuestionPending,
  isTopicInDesk,
  isTurnActive,
  repositionTopicId,
  sameStringArray,
  sortProjects,
  sortTopicsByActivity,
} from './reducer';
export type { TopicDomainIndices } from './reducer';

export {
  createInitialBridgeMeta,
  createInitialConnMeta,
  createInitialCursorMeta,
  createInitialMeta,
  createInitialShellUi,
  EMPTY_RIGHT_RAIL,
  MAX_WORK_TABS,
} from './schema';
export type {
  AnyEntity,
  BridgeMeta,
  ConnMeta,
  CursorMeta,
  EntityRecordMap,
  RightRailSlot,
  RightRailState,
  ShellUiState,
  StoreIndices,
  StoreMeta,
  ThemeMode,
  TurnLiveEntry,
  WorkTab,
} from './schema';

export {
  StoreProvider,
  useAccountIds,
  useActiveRunIds,
  useAllPageOpIds,
  useAllTopicIds,
  useBridgeMeta,
  useCheckpoint,
  useConnMeta,
  useCursorMeta,
  useDeskTopicIds,
  useInflightOps,
  useMeta,
  usePageOp,
  usePendingQuestionIds,
  usePinnedTopicIds,
  useProject,
  useProjectIds,
  useProjectTopicIds,
  useQuestion,
  useRightRail,
  useShellUi,
  useStore,
  useTimerIds,
  useTopic,
  useTopicDesk,
  useTopicIdByNumber,
  useTopicPageOpIds,
  useTopicQuestionIds,
  useTopicTone,
  useTurn,
  useTurnLive,
  useTurnSteps,
} from './selectors';
