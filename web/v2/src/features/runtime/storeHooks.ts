/**
 * EntityStore 窄范围列表订阅 Hooks：
 * 仅订阅目标实体集合的 entity:<type>:<id> 变更，保持快照引用稳定，
 * 避免父组件渲染期直读 store.getEntity() 导致真实 WS delta 下列表停滞，同时不破坏 O(1) 隔离。
 */
import * as React from 'react';
import type { EntityRecordMap } from '@v2/store';
import { useStore } from '@v2/store';
import type { TopicDeskEntity, WsEntityType } from '@v2/shared';

const EMPTY_ARRAY: readonly never[] = Object.freeze([]);
const EMPTY_DESK_MAP: ReadonlyMap<string, TopicDeskEntity> = new Map();

/** 订阅指定实体 ID 集合对应的实体列表（仅当列表中任一实体变更或 ID 列表变更时重算）。 */
export function useEntitiesByIds<K extends WsEntityType>(
  entity: K,
  ids: readonly string[],
  enabled = true,
): readonly EntityRecordMap[K][] {
  const store = useStore();
  const cacheRef = React.useRef<{
    ids: readonly string[];
    versions: number[];
    items: readonly EntityRecordMap[K][];
  }>({
    ids: EMPTY_ARRAY,
    versions: [],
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
    let same = prev.ids === ids && prev.versions.length === ids.length;
    if (same) {
      for (let i = 0; i < ids.length; i += 1) {
        if (prev.versions[i] !== store.getEntityVersion(entity, ids[i])) {
          same = false;
          break;
        }
      }
    }
    if (same) return prev.items;

    const versions: number[] = new Array(ids.length);
    const items: EntityRecordMap[K][] = [];
    for (let i = 0; i < ids.length; i += 1) {
      const id = ids[i];
      versions[i] = store.getEntityVersion(entity, id);
      const rec = store.getEntity(entity, id);
      if (rec) items.push(rec);
    }
    const frozen = Object.freeze(items);
    cacheRef.current = { ids, versions, items: frozen };
    return frozen;
  }, [enabled, entity, ids, store]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 订阅指定话题集合对应的 topic_desk 映射表（供结案/在手分桶随真实 WS 同步刷新）。 */
export function useTopicDesksByIds(
  topicIds: readonly string[],
  enabled = true,
): ReadonlyMap<string, TopicDeskEntity> {
  const store = useStore();
  const cacheRef = React.useRef<{
    ids: readonly string[];
    versions: number[];
    map: ReadonlyMap<string, TopicDeskEntity>;
  }>({
    ids: EMPTY_ARRAY,
    versions: [],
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
    let same = prev.ids === topicIds && prev.versions.length === topicIds.length;
    if (same) {
      for (let i = 0; i < topicIds.length; i += 1) {
        if (prev.versions[i] !== store.getEntityVersion('topic_desk', topicIds[i])) {
          same = false;
          break;
        }
      }
    }
    if (same) return prev.map;

    const versions: number[] = new Array(topicIds.length);
    const next = new Map<string, TopicDeskEntity>();
    for (let i = 0; i < topicIds.length; i += 1) {
      const id = topicIds[i];
      versions[i] = store.getEntityVersion('topic_desk', id);
      const desk = store.getEntity('topic_desk', id);
      if (desk) next.set(id, desk);
    }
    cacheRef.current = { ids: topicIds, versions, map: next };
    return next;
  }, [enabled, store, topicIds]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
