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
  buildAllIndices,
  buildProjectIndices,
  buildQuestionIndices,
  buildTopicIndices,
  buildTurnIndices,
  isTopicInDesk,
  isTurnActive,
  repositionTopicId,
  sameStringArray,
  sortProjects,
  sortTopicsByActivity,
} from './reducer';
export type { TopicDomainIndices } from './reducer';

export {
  createInitialConnMeta,
  createInitialCursorMeta,
  createInitialMeta,
  createInitialShellUi,
  EMPTY_RIGHT_RAIL,
  MAX_WORK_TABS,
} from './schema';
export type {
  AnyEntity,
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
  useActiveRunIds,
  useAllTopicIds,
  useConnMeta,
  useCursorMeta,
  useDeskTopicIds,
  useInflightOps,
  useMeta,
  usePendingQuestionIds,
  usePinnedTopicIds,
  useProject,
  useProjectIds,
  useProjectTopicIds,
  useQuestion,
  useRightRail,
  useShellUi,
  useStore,
  useTopic,
  useTopicDesk,
  useTopicIdByNumber,
  useTurn,
  useTurnLive,
  useTurnSteps,
} from './selectors';
