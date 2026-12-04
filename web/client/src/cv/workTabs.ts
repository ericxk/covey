/** 方案 1 顶部多话题 / 多专项 / 多讨论组工作标签栏的状态与纯函数（持久化到 localStorage）。 */
import { useSyncExternalStore } from 'react';

/** 讨论组（v66）也能挂进标签栏，和话题、专项一起秒切 */
export type WorkTabKind = 'topic' | 'project' | 'discussion';
const KINDS: readonly WorkTabKind[] = ['topic', 'project', 'discussion'];

export interface WorkTab {
  type: WorkTabKind;
  key: string;
}

export const WORK_TABS_KEY = 'covey.workTabs.v1';
export const LAST_WORK_KEY = 'covey.lastWorkPath.v1';
export const MAX_WORK_TABS = 12;

export const tabId = (t: WorkTab): string => `${t.type}:${t.key}`;

export const tabPath = (t: WorkTab): string =>
  t.type === 'project' ? `/projects/${encodeURIComponent(t.key)}`
    : t.type === 'discussion' ? `/discussions/${encodeURIComponent(t.key)}`
      : `/topics/${encodeURIComponent(t.key)}`;

/** 把路径解析成可挂进工作标签栏的项（话题页、专项页或讨论组页）；看板、大厅、设置等不是工作标签 */
export function parseWorkRoute(pathname: string): WorkTab | null {
  const dm: RegExpMatchArray | null = /^\/discussions\/([0-9a-f]{16})$/u.exec(pathname);
  if (dm) return { type: 'discussion', key: dm[1] };
  const tm: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(pathname);
  if (tm) {
    try {
      const key: string = decodeURIComponent(tm[1]);
      return key ? { type: 'topic', key } : null;
    } catch {
      return null;
    }
  }
  const pm: RegExpMatchArray | null = /^\/projects\/([^/]+)(?:\/|$)/u.exec(pathname);
  if (pm) {
    try {
      const key: string = decodeURIComponent(pm[1]);
      return key ? { type: 'project', key } : null;
    } catch {
      return null;
    }
  }
  return null;
}

export const isSettingsPath = (pathname: string): boolean => pathname === '/settings' || pathname.startsWith('/settings/');

/** 往标签列表里加入一项：已存在则保持原位置不变，超出上限则移除最早打开且非当前的那一项 */
export function addTab(tabs: readonly WorkTab[], item: WorkTab, max: number = MAX_WORK_TABS): WorkTab[] {
  const id: string = tabId(item);
  if (tabs.some((x: WorkTab) => tabId(x) === id)) return [...tabs];
  const next: WorkTab[] = [...tabs, item];
  while (next.length > max) next.shift();
  return next;
}

/** 关闭一个标签；若关的是当前所在页，返回应切换到的相邻标签路径（没有标签了则回看板 /） */
export function removeTab(
  tabs: readonly WorkTab[],
  target: WorkTab,
  currentPath: string,
): { tabs: WorkTab[]; nextPath: string | null } {
  const id: string = tabId(target);
  const idx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id);
  if (idx < 0) return { tabs: [...tabs], nextPath: null };
  const next: WorkTab[] = tabs.filter((x: WorkTab) => tabId(x) !== id);
  const cur: WorkTab | null = parseWorkRoute(currentPath);
  const closingActive: boolean = !!cur && tabId(cur) === id;
  if (!closingActive) return { tabs: next, nextPath: null };
  if (!next.length) return { tabs: next, nextPath: '/' };
  const pick: WorkTab = next[Math.min(idx, next.length - 1)];
  return { tabs: next, nextPath: tabPath(pick) };
}

/** 快照加载后清理已不存在的话题或专项标签；discussionKeys 是讨论组列表里的 id，还没取到（null）时讨论组标签不动 */
export function pruneTabs(
  tabs: readonly WorkTab[],
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  discussionKeys: ReadonlySet<string> | null = null,
): WorkTab[] {
  const next: WorkTab[] = tabs.filter((t: WorkTab) => (t.type === 'topic' ? topicKeys.has(t.key)
    : t.type === 'project' ? projectKeys.has(t.key)
      : !discussionKeys || discussionKeys.has(t.key)));
  return next.length === tabs.length ? (tabs as WorkTab[]) : next;
}

/** 校验并还原本地持久化的标签数组 */
export function parseStoredTabs(raw: string | null): WorkTab[] {
  if (!raw) return [];
  try {
    const arr: unknown = JSON.parse(raw);
    if (!Array.isArray(arr)) return [];
    const seen = new Set<string>();
    const out: WorkTab[] = [];
    for (const item of arr) {
      if (!item || typeof item !== 'object') continue;
      const type = (item as { type?: unknown }).type;
      const key = (item as { key?: unknown }).key;
      if (!KINDS.includes(type as WorkTabKind) || typeof key !== 'string' || !key) continue;
      const t: WorkTab = { type: type as WorkTabKind, key };
      const id: string = tabId(t);
      if (seen.has(id)) continue;
      seen.add(id);
      out.push(t);
      if (out.length >= MAX_WORK_TABS) break;
    }
    return out;
  } catch {
    return [];
  }
}

/* ---------- 运行时 store ---------- */

let tabsState: WorkTab[] = (() => {
  try {
    return typeof window === 'undefined' ? [] : parseStoredTabs(window.localStorage.getItem(WORK_TABS_KEY));
  } catch {
    return [];
  }
})();

let lastWorkPathState: string = (() => {
  try {
    const v: string | null = typeof window === 'undefined' ? null : window.localStorage.getItem(LAST_WORK_KEY);
    return v && v.startsWith('/') && !isSettingsPath(v) ? v : '/';
  } catch {
    return '/';
  }
})();

const tabListeners = new Set<() => void>();
const workPathListeners = new Set<() => void>();

function saveTabs(next: WorkTab[]): void {
  if (next.length === tabsState.length && next.every((t: WorkTab, i: number) => tabId(t) === tabId(tabsState[i]))) return;
  tabsState = next;
  try {
    window.localStorage.setItem(WORK_TABS_KEY, JSON.stringify(tabsState));
  } catch {
    /* 静默降级 */
  }
  tabListeners.forEach((fn: () => void) => fn());
}

function saveLastWorkPath(path: string): void {
  if (!path.startsWith('/') || isSettingsPath(path) || path === lastWorkPathState) return;
  lastWorkPathState = path;
  try {
    window.localStorage.setItem(LAST_WORK_KEY, path);
  } catch {
    /* 静默降级 */
  }
  workPathListeners.forEach((fn: () => void) => fn());
}

export function syncRouteToWorkTabs(pathname: string, search = ''): void {
  if (!isSettingsPath(pathname)) {
    saveLastWorkPath(`${pathname}${search}`);
  }
  const parsed: WorkTab | null = parseWorkRoute(pathname);
  if (parsed) {
    saveTabs(addTab(tabsState, parsed));
  }
}

export function closeWorkTab(target: WorkTab, currentPath: string): string | null {
  const res = removeTab(tabsState, target, currentPath);
  saveTabs(res.tabs);
  return res.nextPath;
}

export function closeOtherWorkTabs(currentPath: string): void {
  const cur: WorkTab | null = parseWorkRoute(currentPath);
  saveTabs(cur ? [cur] : []);
}

export function pruneWorkTabs(topicKeys: ReadonlySet<string>, projectKeys: ReadonlySet<string>, discussionKeys: ReadonlySet<string> | null = null): void {
  if (!tabsState.length) return;
  const next: WorkTab[] = pruneTabs(tabsState, topicKeys, projectKeys, discussionKeys);
  if (next !== tabsState) saveTabs(next);
}

export const getLastWorkPath = (): string => lastWorkPathState;

export function useWorkTabs(): readonly WorkTab[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      tabListeners.add(cb);
      return () => tabListeners.delete(cb);
    },
    () => tabsState,
  );
}

export function useLastWorkPath(): string {
  return useSyncExternalStore(
    (cb: () => void) => {
      workPathListeners.add(cb);
      return () => workPathListeners.delete(cb);
    },
    () => lastWorkPathState,
  );
}
