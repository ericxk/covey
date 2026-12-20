export { EntityStore } from './entityStore';
export type { StoreListener } from './entityStore';

export {
  deriveOptimisticPatch,
  executeOptimisticOp,
  OptimisticOpsManager,
} from './optimisticOps';
export type {
  InflightOpRecord,
  InflightStatus,
  OptimisticPatch,
  OptimisticStoreTarget,
} from './optimisticOps';

export {
  buildAllIndices,
  isTopicInDesk,
  isTurnActive,
  sameStringArray,
  sortProjects,
  sortTopicsByActivity,
} from './reducer';

export {
  createInitialMeta,
  createInitialShellUi,
  EMPTY_RIGHT_RAIL,
  MAX_WORK_TABS,
} from './schema';
export type {
  AnyEntity,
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
