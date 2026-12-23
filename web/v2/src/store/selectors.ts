/**
 * React 19 useSyncExternalStore 窄订阅 Hooks：
 * 全部 subscribe / getSnapshot 均经 useCallback 稳定化，杜绝每次渲染拆建监听桶。
 */
import * as React from 'react';
import type {
  CheckpointEntity,
  PageOpEntity,
  ProjectEntity,
  QuestionEntity,
  ToneKey,
  TopicDeskEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import type { EntityStore } from './entityStore';
import type { InflightOpRecord } from './optimisticOps';
import type {
  BridgeMeta,
  ConnMeta,
  CursorMeta,
  RightRailState,
  ShellUiState,
  StoreMeta,
  TurnLiveEntry,
} from './schema';

const EMPTY_STEPS: readonly TurnStepEntity[] = Object.freeze([]);
const EMPTY_IDS: readonly string[] = Object.freeze([]);
const NOOP_UNSUB = (): void => undefined;
const StoreContext = React.createContext<EntityStore | null>(null);

export function StoreProvider({
  store,
  children,
}: {
  store: EntityStore;
  children: React.ReactNode;
}): React.ReactElement {
  return React.createElement(StoreContext.Provider, { value: store }, children);
}

export function useStore(): EntityStore {
  const store = React.useContext(StoreContext);
  if (!store) {
    throw new Error('useStore 必须在 StoreProvider 内调用');
  }
  return store;
}

export function useMeta(): StoreMeta {
  const store = useStore();
  const subscribe = React.useCallback((cb: () => void) => store.subscribeKey('meta', cb), [store]);
  const getSnapshot = React.useCallback(() => store.getMeta(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useConnMeta(): ConnMeta {
  const store = useStore();
  const subscribe = React.useCallback((cb: () => void) => store.subscribeKey('conn', cb), [store]);
  const getSnapshot = React.useCallback(() => store.getConnMeta(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useCursorMeta(): CursorMeta {
  const store = useStore();
  const subscribe = React.useCallback((cb: () => void) => store.subscribeKey('cursor', cb), [store]);
  const getSnapshot = React.useCallback(() => store.getCursorMeta(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useBridgeMeta(): BridgeMeta {
  const store = useStore();
  const subscribe = React.useCallback((cb: () => void) => store.subscribeKey('bridge', cb), [store]);
  const getSnapshot = React.useCallback(() => store.getBridgeMeta(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopic(topicId: string | undefined): TopicEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (topicId ? store.subscribeEntity('topic', topicId, cb) : NOOP_UNSUB),
    [store, topicId],
  );
  const getSnapshot = React.useCallback(
    () => (topicId ? store.getEntity('topic', topicId) : undefined),
    [store, topicId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopicTone(topicId: string | undefined): ToneKey {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (topicId ? store.subscribeKey(`topicTone:${topicId}`, cb) : NOOP_UNSUB),
    [store, topicId],
  );
  const getSnapshot = React.useCallback(
    () => (topicId ? store.getTopicTone(topicId) : 'idle'),
    [store, topicId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopicDesk(topicId: string | undefined): TopicDeskEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (topicId ? store.subscribeEntity('topic_desk', topicId, cb) : NOOP_UNSUB),
    [store, topicId],
  );
  const getSnapshot = React.useCallback(
    () => (topicId ? store.getEntity('topic_desk', topicId) : undefined),
    [store, topicId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopicIdByNumber(num: number | null | undefined): string | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:byNumber', cb),
    [store],
  );
  const getSnapshot = React.useCallback(
    () => (typeof num === 'number' ? store.getTopicIdByNumber(num) : undefined),
    [store, num],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useProject(projectId: string | undefined): ProjectEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (projectId ? store.subscribeEntity('project', projectId, cb) : NOOP_UNSUB),
    [store, projectId],
  );
  const getSnapshot = React.useCallback(
    () => (projectId ? store.getEntity('project', projectId) : undefined),
    [store, projectId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useQuestion(questionId: string | undefined): QuestionEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (questionId ? store.subscribeEntity('question', questionId, cb) : NOOP_UNSUB),
    [store, questionId],
  );
  const getSnapshot = React.useCallback(
    () => (questionId ? store.getEntity('question', questionId) : undefined),
    [store, questionId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTurn(turnId: string | undefined): TurnEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (turnId ? store.subscribeEntity('turn', turnId, cb) : NOOP_UNSUB),
    [store, turnId],
  );
  const getSnapshot = React.useCallback(
    () => (turnId ? store.getEntity('turn', turnId) : undefined),
    [store, turnId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useCheckpoint(jobKey: string | undefined): CheckpointEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (jobKey ? store.subscribeEntity('checkpoint', jobKey, cb) : NOOP_UNSUB),
    [store, jobKey],
  );
  const getSnapshot = React.useCallback(
    () => (jobKey ? store.getEntity('checkpoint', jobKey) : undefined),
    [store, jobKey],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function usePageOp(opId: string | undefined): PageOpEntity | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (opId ? store.subscribeEntity('page_op', opId, cb) : NOOP_UNSUB),
    [store, opId],
  );
  const getSnapshot = React.useCallback(
    () => (opId ? store.getEntity('page_op', opId) : undefined),
    [store, opId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useDeskTopicIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:desk', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getDeskTopicIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function usePinnedTopicIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:pinned', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getPinnedTopicIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useAllTopicIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:topics', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getAllTopicIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useProjectIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:projects', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getProjectIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useProjectTopicIds(projectId: string): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey(`index:projectTopics:${projectId}`, cb),
    [store, projectId],
  );
  const getSnapshot = React.useCallback(
    () => store.getProjectTopicIds(projectId),
    [store, projectId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function usePendingQuestionIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:questions', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getPendingQuestionIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopicQuestionIds(topicId: string | undefined): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (topicId ? store.subscribeKey(`index:topicQuestions:${topicId}`, cb) : NOOP_UNSUB),
    [store, topicId],
  );
  const getSnapshot = React.useCallback(
    () => (topicId ? store.getTopicQuestionIds(topicId) : EMPTY_IDS),
    [store, topicId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTopicPageOpIds(topicId: string | undefined): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (topicId ? store.subscribeKey(`index:topicPageOps:${topicId}`, cb) : NOOP_UNSUB),
    [store, topicId],
  );
  const getSnapshot = React.useCallback(
    () => (topicId ? store.getTopicPageOpIds(topicId) : EMPTY_IDS),
    [store, topicId],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useAllPageOpIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:pageOps', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getAllPageOpIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useAccountIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:accounts', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getAccountIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTimerIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:timers', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getTimerIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTimersSupported(): boolean {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:timersSupported', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.isTimersSupported(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useActiveRunIds(): readonly string[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('index:runs', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getActiveRunIds(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTurnLive(jobKey: string | undefined): TurnLiveEntry | undefined {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (jobKey ? store.subscribeKey(`turnLive:${jobKey}`, cb) : NOOP_UNSUB),
    [store, jobKey],
  );
  const getSnapshot = React.useCallback(
    () => (jobKey ? store.getTurnLive(jobKey) : undefined),
    [store, jobKey],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useTurnSteps(jobKey: string | undefined): readonly TurnStepEntity[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => (jobKey ? store.subscribeKey(`turnSteps:${jobKey}`, cb) : NOOP_UNSUB),
    [store, jobKey],
  );
  const getSnapshot = React.useCallback(
    () => (jobKey ? store.getTurnSteps(jobKey) : EMPTY_STEPS),
    [store, jobKey],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useRightRail(): RightRailState {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('rightRail', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getRightRail(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useShellUi(): ShellUiState {
  const store = useStore();
  const subscribe = React.useCallback((cb: () => void) => store.subscribeKey('ui', cb), [store]);
  const getSnapshot = React.useCallback(() => store.getShellUi(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}

export function useInflightOps(): readonly InflightOpRecord[] {
  const store = useStore();
  const subscribe = React.useCallback(
    (cb: () => void) => store.subscribeKey('inflight', cb),
    [store],
  );
  const getSnapshot = React.useCallback(() => store.getInflightOps(), [store]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}
