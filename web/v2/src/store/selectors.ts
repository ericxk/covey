/**
 * React 19 useSyncExternalStore 窄订阅 Hooks：每个组件只订阅自己关心的实体 ID 或单一索引频道。
 */
import * as React from 'react';
import type {
  ProjectEntity,
  QuestionEntity,
  TopicDeskEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import type { EntityStore } from './entityStore';
import type { InflightOpRecord } from './optimisticOps';
import type { RightRailState, ShellUiState, StoreMeta, TurnLiveEntry } from './schema';

const EMPTY_STEPS: readonly TurnStepEntity[] = Object.freeze([]);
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
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('meta', cb),
    () => store.getMeta(),
  );
}

export function useTopic(topicId: string | undefined): TopicEntity | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (topicId ? store.subscribeEntity('topic', topicId, cb) : () => undefined),
    () => (topicId ? store.getEntity('topic', topicId) : undefined),
  );
}

export function useTopicDesk(topicId: string | undefined): TopicDeskEntity | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (topicId ? store.subscribeEntity('topic_desk', topicId, cb) : () => undefined),
    () => (topicId ? store.getEntity('topic_desk', topicId) : undefined),
  );
}

export function useTopicIdByNumber(num: number | null | undefined): string | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:byNumber', cb),
    () => (typeof num === 'number' ? store.getTopicIdByNumber(num) : undefined),
  );
}

export function useProject(projectId: string | undefined): ProjectEntity | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (projectId ? store.subscribeEntity('project', projectId, cb) : () => undefined),
    () => (projectId ? store.getEntity('project', projectId) : undefined),
  );
}

export function useQuestion(questionId: string | undefined): QuestionEntity | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (questionId ? store.subscribeEntity('question', questionId, cb) : () => undefined),
    () => (questionId ? store.getEntity('question', questionId) : undefined),
  );
}

export function useTurn(turnId: string | undefined): TurnEntity | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (turnId ? store.subscribeEntity('turn', turnId, cb) : () => undefined),
    () => (turnId ? store.getEntity('turn', turnId) : undefined),
  );
}

export function useDeskTopicIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:desk', cb),
    () => store.getDeskTopicIds(),
  );
}

export function usePinnedTopicIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:pinned', cb),
    () => store.getPinnedTopicIds(),
  );
}

export function useAllTopicIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:topics', cb),
    () => store.getAllTopicIds(),
  );
}

export function useProjectIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:projects', cb),
    () => store.getProjectIds(),
  );
}

export function useProjectTopicIds(projectId: string): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey(`index:projectTopics:${projectId}`, cb),
    () => store.getProjectTopicIds(projectId),
  );
}

export function usePendingQuestionIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:questions', cb),
    () => store.getPendingQuestionIds(),
  );
}

export function useActiveRunIds(): readonly string[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('index:runs', cb),
    () => store.getActiveRunIds(),
  );
}

export function useTurnLive(jobKey: string | undefined): TurnLiveEntry | undefined {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (jobKey ? store.subscribeKey(`turnLive:${jobKey}`, cb) : () => undefined),
    () => (jobKey ? store.getTurnLive(jobKey) : undefined),
  );
}

export function useTurnSteps(jobKey: string | undefined): readonly TurnStepEntity[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => (jobKey ? store.subscribeKey(`turnSteps:${jobKey}`, cb) : () => undefined),
    () => (jobKey ? store.getTurnSteps(jobKey) : EMPTY_STEPS),
  );
}

export function useRightRail(): RightRailState {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('rightRail', cb),
    () => store.getRightRail(),
  );
}

export function useShellUi(): ShellUiState {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('ui', cb),
    () => store.getShellUi(),
  );
}

export function useInflightOps(): readonly InflightOpRecord[] {
  const store = useStore();
  return React.useSyncExternalStore(
    (cb) => store.subscribeKey('inflight', cb),
    () => store.getInflightOps(),
  );
}
