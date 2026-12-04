/** 侧栏与专项页的本地交互偏好（无需改动后端契约）：
 *  1. 进专项默认视图：对话优先（默认）或简报优先（covey.projectDefaultView.v1）
 *  2. 侧栏拖拽排序：专项顺序、置顶顺序、同专项/独立话题内顺序（预留跨专项归属迁移扩展口） */
import { useSyncExternalStore } from 'react';

export type ProjectDefaultView = 'chat' | 'brief';

export const PROJECT_DEFAULT_VIEW_KEY = 'covey.projectDefaultView.v1';
export const SIDE_PROJECT_ORDER_KEY = 'covey.sideProjectOrder.v1';
export const SIDE_PIN_ORDER_KEY = 'covey.sidePinOrder.v1';
export const SIDE_TOPIC_ORDER_KEY = 'covey.sideTopicOrder.v1';

/** 侧栏拖拽载体（预留跨专项移入/移出与专项改名的扩展字段） */
export type SideDragItem =
  | { kind: 'project'; key: string }
  | { kind: 'topic'; key: string; zone: 'pinned' | 'project' | 'loose'; projectKey?: string };

export type DropEdge = 'before' | 'after';

export interface SideOrderState {
  projects: readonly string[];
  pins: readonly string[];
  topics: Readonly<Record<string, readonly string[]>>;
}

/** 按本地保存的顺序排列条目：已记录顺序的按自定义顺序排在前面，未记录的新条目按自然优先级排在对应位置 */
export function applySavedOrder<T>(
  items: readonly T[],
  keyOf: (item: T) => string,
  savedOrder: readonly string[] | undefined,
): T[] {
  if (!savedOrder || !savedOrder.length || items.length <= 1) return [...items];
  const rank = new Map<string, number>();
  savedOrder.forEach((k: string, idx: number) => {
    if (!rank.has(k)) rank.set(k, idx);
  });
  return [...items].sort((a: T, b: T) => {
    const ra: number | undefined = rank.get(keyOf(a));
    const rb: number | undefined = rank.get(keyOf(b));
    if (ra !== undefined && rb !== undefined) return ra - rb;
    if (ra !== undefined) return -1;
    if (rb !== undefined) return 1;
    return 0;
  });
}

/** 把 fromKey 挪到 toKey 的 before/after 位置，返回新的唯一键顺序 */
export function reorderKeys(
  currentKeys: readonly string[],
  fromKey: string,
  toKey: string,
  edge: DropEdge,
): string[] {
  if (!fromKey || !toKey || fromKey === toKey) return [...currentKeys];
  const dedup: string[] = [];
  const seen = new Set<string>();
  for (const k of currentKeys) {
    if (!k || seen.has(k)) continue;
    seen.add(k);
    dedup.push(k);
  }
  const rest: string[] = dedup.filter((k: string) => k !== fromKey);
  const idx: number = rest.indexOf(toKey);
  if (idx < 0) return dedup;
  const insertAt: number = edge === 'after' ? idx + 1 : idx;
  rest.splice(insertAt, 0, fromKey);
  return rest;
}

/** 解析字符串数组 JSON */
export function parseKeyList(raw: string | null): string[] {
  if (!raw) return [];
  try {
    const v: unknown = JSON.parse(raw);
    if (!Array.isArray(v)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const item of v) {
      if (typeof item === 'string' && item && !seen.has(item)) {
        seen.add(item);
        out.push(item);
      }
    }
    return out;
  } catch {
    return [];
  }
}

/** 解析分桶字符串数组映射（project_key / loose -> topic keys） */
export function parseTopicOrderMap(raw: string | null): Record<string, string[]> {
  if (!raw) return {};
  try {
    const v: unknown = JSON.parse(raw);
    if (!v || typeof v !== 'object' || Array.isArray(v)) return {};
    const out: Record<string, string[]> = {};
    for (const [k, arr] of Object.entries(v as Record<string, unknown>)) {
      if (!k || !Array.isArray(arr)) continue;
      const clean: string[] = arr.filter((x: unknown): x is string => typeof x === 'string' && !!x);
      if (clean.length) out[k] = clean;
    }
    return out;
  } catch {
    return {};
  }
}

export function parseProjectDefaultView(raw: string | null): ProjectDefaultView {
  return raw === 'brief' ? 'brief' : 'chat';
}

/* ---------- 运行时 store ---------- */

let defaultViewState: ProjectDefaultView = (() => {
  try {
    return typeof window === 'undefined' ? 'chat' : parseProjectDefaultView(window.localStorage.getItem(PROJECT_DEFAULT_VIEW_KEY));
  } catch {
    return 'chat';
  }
})();

let orderState: SideOrderState = (() => {
  try {
    if (typeof window === 'undefined') return { projects: [], pins: [], topics: {} };
    return {
      projects: parseKeyList(window.localStorage.getItem(SIDE_PROJECT_ORDER_KEY)),
      pins: parseKeyList(window.localStorage.getItem(SIDE_PIN_ORDER_KEY)),
      topics: parseTopicOrderMap(window.localStorage.getItem(SIDE_TOPIC_ORDER_KEY)),
    };
  } catch {
    return { projects: [], pins: [], topics: {} };
  }
})();

const viewListeners = new Set<() => void>();
const orderListeners = new Set<() => void>();

export const getProjectDefaultView = (): ProjectDefaultView => defaultViewState;

export function setProjectDefaultView(v: ProjectDefaultView): void {
  if (v === defaultViewState) return;
  defaultViewState = v;
  try {
    window.localStorage.setItem(PROJECT_DEFAULT_VIEW_KEY, v);
  } catch {
    /* 静默降级 */
  }
  viewListeners.forEach((fn: () => void) => fn());
}

export const useProjectDefaultView = (): ProjectDefaultView =>
  useSyncExternalStore(
    (cb: () => void) => {
      viewListeners.add(cb);
      return () => viewListeners.delete(cb);
    },
    getProjectDefaultView,
    () => 'chat',
  );

export const getSideOrder = (): SideOrderState => orderState;

export const useSideOrder = (): SideOrderState =>
  useSyncExternalStore(
    (cb: () => void) => {
      orderListeners.add(cb);
      return () => orderListeners.delete(cb);
    },
    getSideOrder,
    () => orderState,
  );

export function saveProjectOrder(keys: readonly string[]): void {
  const next: string[] = [...keys];
  orderState = { ...orderState, projects: next };
  try {
    window.localStorage.setItem(SIDE_PROJECT_ORDER_KEY, JSON.stringify(next));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

export function savePinOrder(keys: readonly string[]): void {
  const next: string[] = [...keys];
  orderState = { ...orderState, pins: next };
  try {
    window.localStorage.setItem(SIDE_PIN_ORDER_KEY, JSON.stringify(next));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

export function saveTopicOrder(bucket: string, keys: readonly string[]): void {
  if (!bucket) return;
  const nextTopics: Record<string, readonly string[]> = { ...orderState.topics, [bucket]: [...keys] };
  orderState = { ...orderState, topics: nextTopics };
  try {
    window.localStorage.setItem(SIDE_TOPIC_ORDER_KEY, JSON.stringify(nextTopics));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}
