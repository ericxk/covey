/**
 * EntityStore 窄范围列表订阅 Hooks：
 * 仅订阅目标实体集合的 entity:<type>:<id> 变更，直接对比 store.getEntity() 引用（覆盖真源版本与乐观 overlay 变更），
 * 避免父组件渲染期直读导致真实 WS delta 或乐观写下列表停滞，同时保持 O(1) 隔离。
 */
import * as React from 'react';
import type { EntityRecordMap } from '@v2/store';
import { useStore } from '@v2/store';
import type { TopicDeskEntity, TurnEntity, TurnStepEntity, WsEntityType } from '@v2/shared';

const EMPTY_ARRAY: readonly never[] = Object.freeze([]);
const EMPTY_DESK_MAP: ReadonlyMap<string, TopicDeskEntity> = new Map();

/** 订阅指定实体 ID 集合对应的实体列表（按引用比对，同时感知真源 delta 与乐观 overlay 叠层/回滚）。 */
export function useEntitiesByIds<K extends WsEntityType>(
  entity: K,
  ids: readonly string[],
  enabled = true,
): readonly EntityRecordMap[K][] {
  const store = useStore();
  const cacheRef = React.useRef<{
    ids: readonly string[];
    refs: Array<EntityRecordMap[K] | undefined>;
    items: readonly EntityRecordMap[K][];
  }>({
    ids: EMPTY_ARRAY,
    refs: [],
    items: EMPTY_ARRAY,
  });

  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!enabled || ids.length === 0) return () => undefined;
      const unsubs = ids.map((id) => store.subscribeEntity(entity, id, listener));
      return () => {
        for (const unsub of unsubs) unsub();
      };
    },
    [enabled, entity, ids, store],
  );

  const getSnapshot = React.useCallback((): readonly EntityRecordMap[K][] => {
    if (!enabled || ids.length === 0) return EMPTY_ARRAY;
    const prev = cacheRef.current;
    let same = prev.ids === ids && prev.refs.length === ids.length;
    if (same) {
      for (let i = 0; i < ids.length; i += 1) {
        if (!Object.is(prev.refs[i], store.getEntity(entity, ids[i]))) {
          same = false;
          break;
        }
      }
    }
    if (same) return prev.items;

    const refs: Array<EntityRecordMap[K] | undefined> = new Array(ids.length);
    const items: EntityRecordMap[K][] = [];
    for (let i = 0; i < ids.length; i += 1) {
      const rec = store.getEntity(entity, ids[i]);
      refs[i] = rec;
      if (rec) items.push(rec);
    }
    const frozen = Object.freeze(items);
    cacheRef.current = { ids, refs, items: frozen };
    return frozen;
  }, [enabled, entity, ids, store]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 订阅指定话题集合对应的 topic_desk 映射表（按引用比对，即时反映结案/重开乐观写与真实 WS 同步）。 */
export function useTopicDesksByIds(
  topicIds: readonly string[],
  enabled = true,
): ReadonlyMap<string, TopicDeskEntity> {
  const store = useStore();
  const cacheRef = React.useRef<{
    ids: readonly string[];
    refs: Array<TopicDeskEntity | undefined>;
    map: ReadonlyMap<string, TopicDeskEntity>;
  }>({
    ids: EMPTY_ARRAY,
    refs: [],
    map: EMPTY_DESK_MAP,
  });

  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!enabled || topicIds.length === 0) return () => undefined;
      const unsubs = topicIds.map((id) => store.subscribeEntity('topic_desk', id, listener));
      return () => {
        for (const unsub of unsubs) unsub();
      };
    },
    [enabled, store, topicIds],
  );

  const getSnapshot = React.useCallback((): ReadonlyMap<string, TopicDeskEntity> => {
    if (!enabled || topicIds.length === 0) return EMPTY_DESK_MAP;
    const prev = cacheRef.current;
    let same = prev.ids === topicIds && prev.refs.length === topicIds.length;
    if (same) {
      for (let i = 0; i < topicIds.length; i += 1) {
        if (!Object.is(prev.refs[i], store.getEntity('topic_desk', topicIds[i]))) {
          same = false;
          break;
        }
      }
    }
    if (same) return prev.map;

    const refs: Array<TopicDeskEntity | undefined> = new Array(topicIds.length);
    const next = new Map<string, TopicDeskEntity>();
    for (let i = 0; i < topicIds.length; i += 1) {
      const id = topicIds[i];
      const desk = store.getEntity('topic_desk', id);
      refs[i] = desk;
      if (desk) next.set(id, desk);
    }
    cacheRef.current = { ids: topicIds, refs, map: next };
    return next;
  }, [enabled, store, topicIds]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 订阅某话题下 EntityStore 的 turn ID 索引（index:topicTurns:<topicId>）。 */
export function useTopicTurnIds(topicId: string | null | undefined, enabled = true): readonly string[] {
  const store = useStore();
  const cleanId = topicId?.trim() || '';
  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!enabled || !cleanId) return () => undefined;
      return store.subscribeKey(`index:topicTurns:${cleanId}`, listener);
    },
    [cleanId, enabled, store],
  );
  const getSnapshot = React.useCallback(
    () => (!enabled || !cleanId ? EMPTY_ARRAY : store.getTopicTurnIds(cleanId)),
    [cleanId, enabled, store],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 订阅某话题下所有真实 TurnEntity（兼顾新增 turn 与单条 turn 原地状态变更 queued -> running -> done）。 */
export function useTopicTurns(
  topicId: string | null | undefined,
  enabled = true,
): readonly TurnEntity[] {
  const ids = useTopicTurnIds(topicId, enabled);
  return useEntitiesByIds('turn', ids, enabled && Boolean(topicId?.trim()));
}

/** 订阅多条 jobKey 已加载的执行步骤列表（用于聊天框 # 面板提取真实涉及文件）。 */
export function useTurnStepsForJobKeys(
  jobKeys: readonly string[],
  enabled = true,
): readonly TurnStepEntity[] {
  const store = useStore();
  const cacheRef = React.useRef<{
    keys: readonly string[];
    refs: Array<readonly TurnStepEntity[]>;
    flat: readonly TurnStepEntity[];
  }>({
    keys: EMPTY_ARRAY,
    refs: [],
    flat: EMPTY_ARRAY,
  });

  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!enabled || jobKeys.length === 0) return () => undefined;
      const unsubs = jobKeys.map((jk) => store.subscribeKey(`turnSteps:${jk}`, listener));
      return () => {
        for (const unsub of unsubs) unsub();
      };
    },
    [enabled, jobKeys, store],
  );

  const getSnapshot = React.useCallback((): readonly TurnStepEntity[] => {
    if (!enabled || jobKeys.length === 0) return EMPTY_ARRAY;
    const prev = cacheRef.current;
    let same = prev.keys === jobKeys && prev.refs.length === jobKeys.length;
    if (same) {
      for (let i = 0; i < jobKeys.length; i += 1) {
        if (!Object.is(prev.refs[i], store.getTurnSteps(jobKeys[i]))) {
          same = false;
          break;
        }
      }
    }
    if (same) return prev.flat;

    const refs: Array<readonly TurnStepEntity[]> = new Array(jobKeys.length);
    const flat: TurnStepEntity[] = [];
    for (let i = 0; i < jobKeys.length; i += 1) {
      const list = store.getTurnSteps(jobKeys[i]);
      refs[i] = list;
      for (const step of list) flat.push(step);
    }
    const frozen = Object.freeze(flat);
    cacheRef.current = { keys: jobKeys, refs, flat: frozen };
    return frozen;
  }, [enabled, jobKeys, store]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
