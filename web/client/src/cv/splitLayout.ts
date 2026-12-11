/**
 * 桌面端多窗格分屏状态机与纯函数：
 * - 支持单屏、双开（左右 / 上下）、三开（主次 1+2 / 三列均分）、四开（2×2）；
 * - 按浏览器标签页持久化到 sessionStorage，同时将最近模板与比例记到 localStorage；
 * - 负责空槽智能填充、去重切焦轻闪、拖拽边缘停靠、Option+W 顺补与收缩、快捷键解析及右下角唯一水印角标判定。
 */
import { useSyncExternalStore } from 'react';
import type { SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { compareTopicsByRecent, openQuestionKeys, selectTopicView } from './topicSelectors';
import { isSettingsPath, isShortcutBlockedByIme, parseWorkRoute, tabId, tabPath, type WorkTab } from './workTabs';
import { appRoutePath, parseAppItemKey, parseAppRoute } from './workbenchApps';
import { docRoutePath, isDocKeyValid, parseDocKey, parseDocRoute } from './docRoute';

export type SplitMode = 'single' | 'split-2' | 'split-3' | 'split-3-cols' | 'split-4';
export type Split2Dir = 'row' | 'col';
export type PaneCorner = 'bottom-right' | 'other';
export type DropZone = 'left' | 'right' | 'top' | 'bottom' | 'center';

export type PaneTarget =
  | { kind: 'board' }
  | { kind: 'butler'; search?: string; hash?: string }
  | { kind: 'activity'; search?: string; hash?: string }
  | { kind: 'topic'; key: string; search?: string; hash?: string }
  | { kind: 'project'; key: string; sub?: string; search?: string; hash?: string }
  | { kind: 'app'; key: string; search?: string; hash?: string }
  | { kind: 'doc'; key: string; search?: string; hash?: string };

export interface PaneSlot {
  id: string;
  target: PaneTarget;
}

export interface SplitRatios {
  /** 主列比例（双开左右 / 三开主次左格 / 四开左列），范围 0.30..0.70 */
  col: number;
  /** 主行比例（双开上下 / 四开上行），范围 0.30..0.70 */
  row: number;
  /** 三开主次右侧上下分割比例，范围 0.30..0.70 */
  rowR: number;
  /** 三列均分前两列比例（第三列为 1 - c1 - c2） */
  cols3: [number, number];
}

export interface SplitLayoutState {
  mode: SplitMode;
  split2Dir: Split2Dir;
  panes: PaneSlot[];
  focusedPaneId: string;
  maximizedPaneId: string | null;
  ratios: SplitRatios;
  flashPaneId: string | null;
  flashSeq: number;
}

export interface SplitPref {
  lastSplitMode: Exclude<SplitMode, 'single'>;
  split2Dir: Split2Dir;
  ratios: SplitRatios;
}

export interface SplitShortcutKeyEvent {
  key: string;
  code?: string;
  keyCode?: number;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  isComposing?: boolean;
}

export type SplitShortcutAction =
  | { type: 'mode'; mode: SplitMode }
  | { type: 'toggle-split-2' }
  | { type: 'focus-dir'; dir: 'left' | 'right' | 'up' | 'down' }
  | { type: 'toggle-maximize' }
  | { type: 'close-pane' };

export const SPLIT_SESSION_KEY = 'covey.splitSession.v1';
export const SPLIT_PREF_KEY = 'covey.splitLayout.v1';
export const MIN_PANE_W = 360;
export const MIN_PANE_H = 300;
export const MIN_SPLIT_VIEWPORT_W = 880;
export const AUTO_MINI_SIDE_MAX_W = 1199;
export const RATIO_MIN = 0.3;
export const RATIO_MAX = 0.7;
export const DROP_EDGE_FRAC = 0.28;

const PANE_IDS: readonly string[] = ['p1', 'p2', 'p3', 'p4'];

export const DEFAULT_RATIOS: SplitRatios = {
  col: 0.5,
  row: 0.5,
  rowR: 0.5,
  cols3: [1 / 3, 1 / 3],
};

export const modePaneCount = (mode: SplitMode): number => {
  switch (mode) {
    case 'single': return 1;
    case 'split-2': return 2;
    case 'split-3':
    case 'split-3-cols': return 3;
    case 'split-4': return 4;
  }
};

export const defaultColRatio = (mode: SplitMode): number => (mode === 'split-3' ? 0.52 : 0.5);

function normalizeSearch(raw: string): string {
  if (!raw || raw === '?') return '';
  return raw.startsWith('?') ? raw : `?${raw}`;
}

function normalizeHash(raw: string): string {
  if (!raw || raw === '#') return '';
  return raw.startsWith('#') ? raw : `#${raw}`;
}

/** 把路径解析成可分屏的目标对象（完整保留管家、话题、专项的查询参数与锚点）；设置页、搜索页等非工作区目标返回 null */
export function parsePaneTarget(pathname: string, search = '', hash = ''): PaneTarget | null {
  const cleanPath: string = pathname.split(/[?#]/u)[0] || '/';
  const inlineSearch: string = pathname.includes('?') ? `?${pathname.split('?')[1].split('#')[0]}` : '';
  const inlineHash: string = pathname.includes('#') ? `#${pathname.split('#').slice(1).join('#')}` : '';
  const rawSearch: string = normalizeSearch(search || inlineSearch);
  const rawHash: string = normalizeHash(hash || inlineHash);
  const extras: { search?: string; hash?: string } = {
    ...(rawSearch ? { search: rawSearch } : {}),
    ...(rawHash ? { hash: rawHash } : {}),
  };
  if (cleanPath === '/') return { kind: 'board' };
  if (cleanPath === '/butler') return { kind: 'butler', ...extras };
  if (cleanPath === '/activity') return { kind: 'activity', ...extras };
  const am = parseAppRoute(cleanPath);
  if (am) return { kind: 'app', key: am.key, ...extras };
  const dm = parseDocRoute(cleanPath);
  if (dm) return { kind: 'doc', key: dm.key, ...extras };
  const tm: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(cleanPath);
  if (tm) {
    try {
      const key: string = decodeURIComponent(tm[1]);
      if (!key) return null;
      return { kind: 'topic', key, ...extras };
    } catch {
      return null;
    }
  }
  const pm: RegExpMatchArray | null = /^\/projects\/([^/]+)(\/.*)?$/u.exec(cleanPath);
  if (pm) {
    try {
      const key: string = decodeURIComponent(pm[1]);
      if (!key) return null;
      const sub: string = pm[2] && pm[2] !== '/' ? pm[2] : '';
      return sub ? { kind: 'project', key, sub, ...extras } : { kind: 'project', key, ...extras };
    } catch {
      return null;
    }
  }
  return null;
}

export function paneTargetPath(target: PaneTarget): string {
  return `${paneTargetPathname(target)}${paneTargetSearch(target)}${paneTargetHash(target)}`;
}

export function paneTargetPathname(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return '/';
    case 'butler': return '/butler';
    case 'activity': return '/activity';
    case 'topic': return `/topics/${encodeURIComponent(target.key)}`;
    case 'project': return `/projects/${encodeURIComponent(target.key)}${target.sub ?? ''}`;
    case 'app': {
      const parsed = parseAppItemKey(target.key);
      return parsed ? appRoutePath(parsed.pluginId, parsed.entryId) : `/apps/${target.key}`;
    }
    case 'doc': return docRoutePath(target.key);
  }
}

export function paneTargetSearch(target: PaneTarget): string {
  return target.kind === 'board' ? '' : (target.search ?? '');
}

export function paneTargetHash(target: PaneTarget): string {
  return target.kind === 'board' ? '' : (target.hash ?? '');
}

/** 计算单个窗格的隔离路由位置：仅当该窗格正聚焦且顶层路由 pathname、search 与目标锚点都一致时才复用顶层 Location，
 *  避免切焦或点击顶栏标签时的 1 帧过渡期把另一页路由错传进当前窗格组件。 */
export function resolvePaneLocation<L extends { pathname: string; search: string; hash: string; state: unknown; key: string }>(
  pane: PaneSlot,
  focusedPaneId: string,
  topLocation: L,
  cache: Map<string, L>,
): L {
  const pathname: string = paneTargetPathname(pane.target);
  const search: string = paneTargetSearch(pane.target);
  const hash: string = paneTargetHash(pane.target);
  if (
    pane.id === focusedPaneId
    && topLocation.pathname === pathname
    && topLocation.search === search
    && (!hash || topLocation.hash === hash)
  ) {
    return topLocation;
  }
  const cacheKey: string = `${pane.id}|${pathname}${search}${hash}`;
  const cached: L | undefined = cache.get(cacheKey);
  if (cached) return cached;
  const created = { pathname, search, hash, state: null, key: `sp-${pane.id}-${pathname}${search}${hash}` } as L;
  if (cache.size > 64) cache.clear();
  cache.set(cacheKey, created);
  return created;
}

/** 目标的规范身份标识（与 WorkTab 的 tabId 对齐，看板为 'board'） */
export function paneTargetId(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return 'board';
    case 'butler': return 'butler:butler';
    case 'activity': return 'activity:activity';
    case 'topic': return `topic:${target.key}`;
    case 'project': return `project:${target.key}`;
    case 'app': return `app:${target.key}`;
    case 'doc': return `doc:${target.key}`;
  }
}

/** 对应到 KeepAlivePool 静态或动态保活槽位的 key */
export function paneSlotKey(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return '/';
    case 'butler': return '/butler';
    case 'activity': return '/activity';
    case 'topic': return `dyn:topic:${target.key}`;
    case 'project': return `dyn:project:${target.key}`;
    case 'app': return `dyn:app:${target.key}`;
    case 'doc': return `dyn:doc:${target.key}`;
  }
}

export function workTabToTarget(tab: WorkTab): PaneTarget {
  if (tab.type === 'butler') return { kind: 'butler' };
  if (tab.type === 'activity') return { kind: 'activity' };
  if (tab.type === 'project') return { kind: 'project', key: tab.key };
  if (tab.type === 'app') return { kind: 'app', key: tab.key };
  if (tab.type === 'doc') return { kind: 'doc', key: tab.key };
  return { kind: 'topic', key: tab.key };
}

export function targetToWorkTab(target: PaneTarget): WorkTab | null {
  if (target.kind === 'board') return null;
  if (target.kind === 'butler') return { type: 'butler', key: 'butler' };
  if (target.kind === 'activity') return { type: 'activity', key: 'activity' };
  if (target.kind === 'project') return { type: 'project', key: target.key };
  if (target.kind === 'app') return { type: 'app', key: target.key };
  if (target.kind === 'doc') return { type: 'doc', key: target.key };
  return { type: 'topic', key: target.key };
}

/** 夹紧单轴分割比例：同时满足 30%–70% 与最小窗格像素（横向 >=360px、纵向 >=300px） */
export function clampSplitRatio(ratio: number, totalPx: number, minPx: number = MIN_PANE_W): number {
  const safe: number = Number.isFinite(ratio) ? ratio : 0.5;
  const minFrac: number = totalPx > 0 ? Math.min(0.5, minPx / totalPx) : RATIO_MIN;
  const lo: number = Math.max(RATIO_MIN, minFrac);
  const hi: number = Math.min(RATIO_MAX, 1 - minFrac);
  if (lo >= hi) return 0.5;
  return Math.max(lo, Math.min(hi, safe));
}

/** 夹紧三列均分前两列比例：确保每列 >= 360px 且 >= 22% */
export function clampCols3(c1: number, c2: number, totalPx: number): [number, number] {
  const minFrac: number = Math.max(0.22, totalPx > 0 ? MIN_PANE_W / totalPx : 0.25);
  if (minFrac * 3 >= 1) return [1 / 3, 1 / 3];
  const a: number = Math.max(minFrac, Math.min(1 - minFrac * 2, Number.isFinite(c1) ? c1 : 1 / 3));
  const b: number = Math.max(minFrac, Math.min(1 - a - minFrac, Number.isFinite(c2) ? c2 : 1 / 3));
  return [a, b];
}

/** 当前容器尺寸能否启用指定分屏模式 */
export function canUseMode(mode: SplitMode, stageWidth: number, stageHeight = 720): boolean {
  if (mode === 'single') return true;
  if (stageWidth < MIN_PANE_W * 2) return false;
  if (mode === 'split-3-cols') return stageWidth >= MIN_PANE_W * 3;
  if (mode === 'split-3' || mode === 'split-4') return stageHeight >= MIN_PANE_H * 2;
  return true;
}

/** 视口宽度小于 880px 时软退为单屏（仅影响展示，不清空底层分屏状态） */
export function effectiveModeForViewport(state: SplitLayoutState, viewportWidth: number): SplitMode {
  if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) return 'single';
  if (state.maximizedPaneId) return 'single';
  return state.mode;
}

/** 在 1024px 档桌面（880..1199px）进入分屏时自动把侧栏收成 52px 图标轨 */
export function shouldAutoMiniSideForSplit(state: SplitLayoutState, viewportWidth: number): boolean {
  if (viewportWidth < MIN_SPLIT_VIEWPORT_W || viewportWidth > AUTO_MINI_SIDE_MAX_W) return false;
  return state.mode !== 'single' && !state.maximizedPaneId;
}

/** 计算窗格在当前可见网格里是否是唯一的右下角叶子窗格（托管态仅该格让出 118px 水印） */
export function paneCornerOf(
  mode: SplitMode,
  split2Dir: Split2Dir,
  index: number,
  maximizedPaneId: string | null,
  paneId: string,
): PaneCorner {
  if (maximizedPaneId) return paneId === maximizedPaneId ? 'bottom-right' : 'other';
  switch (mode) {
    case 'single':
      return index === 0 ? 'bottom-right' : 'other';
    case 'split-2':
      // 左右双开右格、上下双开下格均为索引 1
      return (split2Dir === 'row' || split2Dir === 'col') && index === 1 ? 'bottom-right' : 'other';
    case 'split-3':
      // 主次 1+2：0 为左通高，1 为右上，2 为右下
      return index === 2 ? 'bottom-right' : 'other';
    case 'split-3-cols':
      // 三列均分：2 为最右列
      return index === 2 ? 'bottom-right' : 'other';
    case 'split-4':
      // 2×2 四宫格：0 左上、1 右上、2 左下、3 右下
      return index === 3 ? 'bottom-right' : 'other';
  }
}

/** 计算每个可见窗格在平铺 CSS Grid 中的行列定位，保证切换分屏/最大化时不换父节点、零卸载 */
export function paneGridPlacement(
  mode: SplitMode,
  split2Dir: Split2Dir,
  index: number,
  maximized: boolean,
): { gridColumn: string; gridRow: string } {
  if (maximized || mode === 'single') return { gridColumn: '1 / -1', gridRow: '1 / -1' };
  if (mode === 'split-2') {
    if (split2Dir === 'col') {
      return { gridColumn: '1', gridRow: index === 0 ? '1' : '2' };
    }
    return { gridColumn: index === 0 ? '1' : '2', gridRow: '1' };
  }
  if (mode === 'split-3') {
    if (index === 0) return { gridColumn: '1', gridRow: '1 / 3' };
    if (index === 1) return { gridColumn: '2', gridRow: '1' };
    return { gridColumn: '2', gridRow: '2' };
  }
  if (mode === 'split-3-cols') {
    return { gridColumn: String(index + 1), gridRow: '1' };
  }
  // split-4 (2×2)
  const col: string = index % 2 === 0 ? '1' : '2';
  const row: string = index < 2 ? '1' : '2';
  return { gridColumn: col, gridRow: row };
}

/** 识别指针落在目标窗格的 28% 四周边缘停靠区还是中央 44% 替换区 */
export function resolveDropZone(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
): DropZone {
  if (rect.width <= 0 || rect.height <= 0) return 'center';
  const rx: number = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  const ry: number = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
  const dl: number = rx;
  const dr: number = 1 - rx;
  const dt: number = ry;
  const db: number = 1 - ry;
  const minEdge: number = Math.min(dl, dr, dt, db);
  if (minEdge > DROP_EDGE_FRAC) return 'center';
  if (minEdge === dl) return 'left';
  if (minEdge === dr) return 'right';
  if (minEdge === dt) return 'top';
  return 'bottom';
}

export function createInitialSplitState(initialTarget: PaneTarget = { kind: 'board' }): SplitLayoutState {
  return {
    mode: 'single',
    split2Dir: 'row',
    panes: [{ id: 'p1', target: initialTarget }],
    focusedPaneId: 'p1',
    maximizedPaneId: null,
    ratios: { ...DEFAULT_RATIOS, cols3: [...DEFAULT_RATIOS.cols3] as [number, number] },
    flashPaneId: null,
    flashSeq: 0,
  };
}

/** 返回当前生效（可见）的窗格列表；若处于最大化或窄屏软退，只含聚焦/最大化那一格 */
export function visiblePanesOf(state: SplitLayoutState, viewportWidth = 1440): PaneSlot[] {
  if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
    const focused: PaneSlot = state.panes.find((p: PaneSlot) => p.id === state.focusedPaneId) ?? state.panes[0];
    return focused ? [focused] : [];
  }
  if (state.maximizedPaneId) {
    const maxPane: PaneSlot | undefined = state.panes.find((p: PaneSlot) => p.id === state.maximizedPaneId);
    if (maxPane) return [maxPane];
  }
  const count: number = modePaneCount(state.mode);
  return state.panes.slice(0, count);
}

/** 查询某个目标当前位于第几个可见窗格（1-based），未上屏返回 0 */
export function paneIndexOfTarget(state: SplitLayoutState, targetId: string, viewportWidth = 1440): number {
  const vis: PaneSlot[] = visiblePanesOf(state, viewportWidth);
  const idx: number = vis.findIndex((p: PaneSlot) => paneTargetId(p.target) === targetId);
  return idx >= 0 ? idx + 1 : 0;
}

export function findPaneByTarget(state: SplitLayoutState, targetId: string): PaneSlot | undefined {
  return state.panes.find((p: PaneSlot) => paneTargetId(p.target) === targetId);
}

export function focusedPaneOf(state: SplitLayoutState): PaneSlot {
  return state.panes.find((p: PaneSlot) => p.id === state.focusedPaneId) ?? state.panes[0];
}

function nextFreePaneId(existing: readonly PaneSlot[]): string {
  const used = new Set<string>(existing.map((p: PaneSlot) => p.id));
  for (const id of PANE_IDS) {
    if (!used.has(id)) return id;
  }
  return `p${existing.length + 1}`;
}

/** 空槽智能填充候选题排序：未上屏已开工作标签 → 看板 → 活跃待处理话题（等你/停住/卡住/在做/未读）→ 管家 → 活跃专项 */
export function smartFillTargets(
  excludeIds: ReadonlySet<string>,
  needed: number,
  workTabs: readonly WorkTab[],
  snap: SnapshotResponse | undefined,
  live = true,
): PaneTarget[] {
  if (needed <= 0) return [];
  const out: PaneTarget[] = [];
  const used = new Set<string>(excludeIds);

  const pushIfNew = (target: PaneTarget): boolean => {
    const id: string = paneTargetId(target);
    if (used.has(id)) return false;
    used.add(id);
    out.push(target);
    return out.length >= needed;
  };

  // 1. 已打开但未上屏的工作标签（优先常驻签，其次预览签）
  const orderedTabs: WorkTab[] = [
    ...workTabs.filter((t: WorkTab) => !t.preview),
    ...workTabs.filter((t: WorkTab) => Boolean(t.preview)),
  ];
  for (const tab of orderedTabs) {
    if (pushIfNew(workTabToTarget(tab))) return out;
  }

  // 2. 看板（若尚未上屏）
  if (pushIfNew({ kind: 'board' })) return out;

  // 3. 活跃话题（按紧急度：等你 / 停住 / 卡住 / 在做 / 未读 → 最近更新）
  if (snap?.topics?.length) {
    const qKeys: Set<string> = openQuestionKeys(snap);
    const ranked: { topic: SnapshotTopic; score: number }[] = [];
    for (const t of snap.topics) {
      if (t.kind !== 'topic') continue;
      const v = selectTopicView(t, { qKeys, live });
      let score = 0;
      if (v.waiting) score += 500;
      if (v.stopped) score += 400;
      if (v.stuck) score += 350;
      if (v.doing) score += 300;
      if (v.unreadResult) score += 200;
      if (v.cancelled) score -= 500;
      ranked.push({ topic: t, score });
    }
    ranked.sort((a, b) => (b.score !== a.score ? b.score - a.score : compareTopicsByRecent(a.topic, b.topic, { qKeys, live })));
    for (const r of ranked) {
      if (pushIfNew({ kind: 'topic', key: r.topic.key })) return out;
    }
  }

  // 4. 管家
  if (snap?.butler_key) {
    if (pushIfNew({ kind: 'butler' })) return out;
  }

  // 5. 活跃专项负责人页
  if (snap?.projects?.length) {
    const sortedProj = [...snap.projects].sort((a, b) => b.updated_at - a.updated_at);
    for (const p of sortedProj) {
      if (pushIfNew({ kind: 'project', key: p.key })) return out;
    }
  }

  return out;
}

/** 切换布局模式：增格时智能填充未上屏候选，减格时优先保留当前聚焦格 */
export function setSplitModePure(
  state: SplitLayoutState,
  targetMode: SplitMode,
  workTabs: readonly WorkTab[],
  snap: SnapshotResponse | undefined,
  opts: { split2Dir?: Split2Dir; live?: boolean } = {},
): SplitLayoutState {
  const wantCount: number = modePaneCount(targetMode);
  const nextDir: Split2Dir = opts.split2Dir ?? state.split2Dir;
  let nextPanes: PaneSlot[] = [...state.panes];
  let nextFocused: string = state.focusedPaneId;

  if (wantCount < nextPanes.length) {
    // 保留聚焦格在前 wantCount 格中，尽量维持原有顺序
    const focusIdx: number = nextPanes.findIndex((p: PaneSlot) => p.id === nextFocused);
    if (focusIdx >= wantCount) {
      const [focused] = nextPanes.splice(focusIdx, 1);
      nextPanes = [...nextPanes.slice(0, wantCount - 1), focused];
    } else {
      nextPanes = nextPanes.slice(0, wantCount);
    }
  } else if (wantCount > nextPanes.length) {
    const used = new Set<string>(nextPanes.map((p: PaneSlot) => paneTargetId(p.target)));
    const fills: PaneTarget[] = smartFillTargets(used, wantCount - nextPanes.length, workTabs, snap, opts.live ?? true);
    for (const t of fills) {
      nextPanes.push({ id: nextFreePaneId(nextPanes), target: t });
    }
  }

  // 如果可用页面实在少于目标格数，按实际填充格数降级模式，绝不产生重复目标
  let resolvedMode: SplitMode = targetMode;
  if (nextPanes.length < wantCount) {
    if (nextPanes.length <= 1) resolvedMode = 'single';
    else if (nextPanes.length === 2) resolvedMode = 'split-2';
    else if (nextPanes.length === 3) resolvedMode = targetMode === 'split-3-cols' ? 'split-3-cols' : 'split-3';
  }

  if (!nextPanes.some((p: PaneSlot) => p.id === nextFocused)) {
    nextFocused = nextPanes[0]?.id ?? 'p1';
  }

  // 从其他模式切到主次三开且比例仍在默认 0.5 时，温和给左主格 52%
  const nextRatios: SplitRatios = {
    ...state.ratios,
    cols3: [...state.ratios.cols3] as [number, number],
    col: resolvedMode === 'split-3' && state.mode !== 'split-3' && Math.abs(state.ratios.col - 0.5) < 0.005
      ? 0.52
      : resolvedMode !== 'split-3' && state.mode === 'split-3' && Math.abs(state.ratios.col - 0.52) < 0.005
        ? 0.5
        : state.ratios.col,
  };

  return {
    ...state,
    mode: resolvedMode,
    split2Dir: nextDir,
    panes: nextPanes,
    focusedPaneId: nextFocused,
    maximizedPaneId: null,
    ratios: nextRatios,
  };
}

/** 用智能填充刷新除聚焦格之外的其余分屏格（右键菜单「智能填充」） */
export function smartRefillOtherPanesPure(
  state: SplitLayoutState,
  workTabs: readonly WorkTab[],
  snap: SnapshotResponse | undefined,
  live = true,
): SplitLayoutState {
  if (state.panes.length <= 1) return state;
  const focused: PaneSlot = focusedPaneOf(state);
  const used = new Set<string>([paneTargetId(focused.target)]);
  const fills: PaneTarget[] = smartFillTargets(used, state.panes.length - 1, workTabs, snap, live);
  if (!fills.length) return state;
  let fi = 0;
  const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot) => {
    if (p.id === focused.id) return p;
    const replacement: PaneTarget | undefined = fills[fi++];
    return replacement ? { ...p, target: replacement } : p;
  });
  return { ...state, panes: nextPanes, maximizedPaneId: null };
}

/** 在指定格（默认聚焦格）打开目标：
 *  - 若目标已在另一格展示（且不是同一格换子视图如 project/brief），直接切焦并轻闪该格，不双开；
 *  - 若传入 preserveFocus（如非聚焦窗格静默去掉 ?fetch=1 或旧路径重定向），仅原地更新本窗格，绝不抢占当前聚焦格；
 *  - 若目标就在当前格（或允许替换当前格），原地更新目标。 */
export function openInPanePure(
  state: SplitLayoutState,
  target: PaneTarget,
  opts: { paneId?: string; flashIfAlreadyOpen?: boolean; preserveFocus?: boolean } = {},
): { state: SplitLayoutState; focusedExisting: boolean } {
  const id: string = paneTargetId(target);
  const requestedId: string | undefined = opts.paneId;
  const targetPaneId: string = requestedId && state.panes.some((p: PaneSlot) => p.id === requestedId)
    ? requestedId
    : focusedPaneOf(state).id;
  const existing: PaneSlot | undefined = state.panes.find((p: PaneSlot) => paneTargetId(p.target) === id);

  if (existing && existing.id !== targetPaneId) {
    // 非聚焦格静默回退看板而别格已展示看板：直接关闭该失效格，绝不抢占焦点或产生双看板
    if (opts.preserveFocus && targetPaneId !== state.focusedPaneId && target.kind === 'board' && state.panes.length > 1) {
      return { focusedExisting: false, state: closePanePure(state, targetPaneId) };
    }
    // 已在别格打开：直接切焦过去并轻闪顶条；若本来在别格最大化，切焦时顺带解除最大化以便看到目标格
    const keepMax: string | null = state.maximizedPaneId && state.maximizedPaneId !== existing.id ? null : state.maximizedPaneId;
    const samePath: boolean = paneTargetPath(existing.target) === paneTargetPath(target);
    const nextPanes: PaneSlot[] = samePath
      ? state.panes
      : state.panes.map((p: PaneSlot) => (p.id === existing.id ? { ...p, target } : p));
    return {
      focusedExisting: true,
      state: {
        ...state,
        panes: nextPanes,
        focusedPaneId: existing.id,
        maximizedPaneId: keepMax,
        flashPaneId: opts.flashIfAlreadyOpen === false ? state.flashPaneId : existing.id,
        flashSeq: opts.flashIfAlreadyOpen === false ? state.flashSeq : state.flashSeq + 1,
      },
    };
  }

  const curPane: PaneSlot | undefined = state.panes.find((p: PaneSlot) => p.id === targetPaneId);
  const nextFocused: string = opts.preserveFocus ? state.focusedPaneId : targetPaneId;
  const nextMax: string | null = !opts.preserveFocus && state.maximizedPaneId && state.maximizedPaneId !== targetPaneId
    ? null
    : state.maximizedPaneId;
  if (
    curPane
    && paneTargetPath(curPane.target) === paneTargetPath(target)
    && nextFocused === state.focusedPaneId
    && nextMax === state.maximizedPaneId
  ) {
    return { focusedExisting: false, state };
  }
  const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot) => (p.id === targetPaneId ? { ...p, target } : p));
  return {
    focusedExisting: false,
    state: {
      ...state,
      panes: nextPanes,
      focusedPaneId: nextFocused,
      maximizedPaneId: nextMax,
    },
  };
}

/** 把目标送入分屏（Option+点击 / ⌘K ⊞ / Option+Enter）：
 *  - 若目标已在别格展示：直接切焦轻闪；
 *  - 单屏时自动扩为双开并把目标放在右格聚焦；
 *  - 双开时扩为主次三开放在右上格聚焦；
 *  - 三开时扩为四开放在第四格聚焦；
 *  - 四开时替换非聚焦的相邻格（或当前聚焦格之外的最后一个格）并聚焦。 */
export function openInNewSplitPure(
  state: SplitLayoutState,
  target: PaneTarget,
): SplitLayoutState {
  const id: string = paneTargetId(target);
  const existing: PaneSlot | undefined = state.panes.find((p: PaneSlot) => paneTargetId(p.target) === id);
  if (existing) {
    const samePath: boolean = paneTargetPath(existing.target) === paneTargetPath(target);
    const nextPanes: PaneSlot[] = samePath
      ? state.panes
      : state.panes.map((p: PaneSlot) => (p.id === existing.id ? { ...p, target } : p));
    return {
      ...state,
      panes: nextPanes,
      focusedPaneId: existing.id,
      maximizedPaneId: null,
      flashPaneId: existing.id,
      flashSeq: state.flashSeq + 1,
    };
  }

  if (state.mode === 'single' || state.panes.length < 2) {
    const newId: string = nextFreePaneId(state.panes);
    const base: PaneSlot = state.panes[0] ?? { id: 'p1', target: { kind: 'board' } };
    return {
      ...state,
      mode: 'split-2',
      split2Dir: 'row',
      panes: [base, { id: newId, target }],
      focusedPaneId: newId,
      maximizedPaneId: null,
    };
  }

  if (state.panes.length === 2) {
    const newId: string = nextFreePaneId(state.panes);
    return {
      ...state,
      mode: 'split-3',
      panes: [...state.panes, { id: newId, target }],
      focusedPaneId: newId,
      maximizedPaneId: null,
      ratios: { ...state.ratios, col: Math.abs(state.ratios.col - 0.5) < 0.005 ? 0.52 : state.ratios.col },
    };
  }

  if (state.panes.length === 3) {
    const newId: string = nextFreePaneId(state.panes);
    return {
      ...state,
      mode: 'split-4',
      panes: [...state.panes, { id: newId, target }],
      focusedPaneId: newId,
      maximizedPaneId: null,
    };
  }

  // 四开已满：替换非聚焦的最末格，保住用户正在看的那一格
  const replaceIdx: number = state.panes.findIndex((p: PaneSlot, i: number) => i === state.panes.length - 1 && p.id !== state.focusedPaneId) >= 0
    ? state.panes.length - 1
    : state.panes.findIndex((p: PaneSlot) => p.id !== state.focusedPaneId);
  const idx: number = replaceIdx >= 0 ? replaceIdx : state.panes.length - 1;
  const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot, i: number) => (i === idx ? { ...p, target } : p));
  return {
    ...state,
    panes: nextPanes,
    focusedPaneId: nextPanes[idx].id,
    maximizedPaneId: null,
  };
}

/** 拖拽标签、侧栏项或窗格手柄停靠到目标窗格的边缘或中央 */
export function dockTargetToPanePure(
  state: SplitLayoutState,
  source: { target: PaneTarget; fromPaneId?: string },
  targetPaneId: string,
  zone: DropZone,
): SplitLayoutState {
  const targetIdx: number = state.panes.findIndex((p: PaneSlot) => p.id === targetPaneId);
  if (targetIdx < 0) return state;

  const srcId: string = paneTargetId(source.target);
  const existingIdx: number = state.panes.findIndex((p: PaneSlot) => paneTargetId(p.target) === srcId);

  // 中央 44%：窗格互换或替换目标格内容
  if (zone === 'center') {
    if (existingIdx >= 0) {
      if (existingIdx === targetIdx) return { ...state, focusedPaneId: targetPaneId };
      const nextPanes: PaneSlot[] = [...state.panes];
      const a: PaneSlot = nextPanes[existingIdx];
      const b: PaneSlot = nextPanes[targetIdx];
      nextPanes[existingIdx] = { ...a, target: b.target };
      nextPanes[targetIdx] = { ...b, target: a.target };
      return { ...state, panes: nextPanes, focusedPaneId: targetPaneId, maximizedPaneId: null };
    }
    const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot, i: number) => (i === targetIdx ? { ...p, target: source.target } : p));
    return { ...state, panes: nextPanes, focusedPaneId: targetPaneId, maximizedPaneId: null };
  }

  // 如果拖来的是已有窗格的手柄，且就在多窗格里拖到另一格边缘：先把它从原位抽离，再重新插入
  if (existingIdx >= 0 && state.panes.length > 1) {
    if (existingIdx === targetIdx) return state;
    const nextPanes: PaneSlot[] = [...state.panes];
    const [moved] = nextPanes.splice(existingIdx, 1);
    const newTargetIdx: number = nextPanes.findIndex((p: PaneSlot) => p.id === targetPaneId);
    const insertAt: number = zone === 'left' || zone === 'top' ? Math.max(0, newTargetIdx) : Math.min(nextPanes.length, newTargetIdx + 1);
    nextPanes.splice(insertAt, 0, moved);
    const nextDir: Split2Dir = state.mode === 'split-2' ? (zone === 'top' || zone === 'bottom' ? 'col' : 'row') : state.split2Dir;
    return { ...state, split2Dir: nextDir, panes: nextPanes, focusedPaneId: moved.id, maximizedPaneId: null };
  }

  // 单屏拖入边缘 → 双开（左右或上下）
  if (state.mode === 'single' || state.panes.length === 1) {
    if (existingIdx === 0) return state;
    const dir: Split2Dir = zone === 'top' || zone === 'bottom' ? 'col' : 'row';
    const newSlot: PaneSlot = { id: nextFreePaneId(state.panes), target: source.target };
    const nextPanes: PaneSlot[] = zone === 'left' || zone === 'top'
      ? [newSlot, state.panes[0]]
      : [state.panes[0], newSlot];
    return {
      ...state,
      mode: 'split-2',
      split2Dir: dir,
      panes: nextPanes,
      focusedPaneId: newSlot.id,
      maximizedPaneId: null,
    };
  }

  // 双开拖入边缘 → 扩为主次三开（1+2）
  if (state.panes.length === 2) {
    const newSlot: PaneSlot = { id: nextFreePaneId(state.panes), target: source.target };
    let nextPanes: PaneSlot[];
    if (targetIdx === 0 && zone === 'left') {
      nextPanes = [newSlot, state.panes[0], state.panes[1]];
    } else if (targetIdx === 1 && zone === 'top') {
      nextPanes = [state.panes[0], newSlot, state.panes[1]];
    } else {
      nextPanes = [state.panes[0], state.panes[1], newSlot];
    }
    return {
      ...state,
      mode: 'split-3',
      panes: nextPanes,
      focusedPaneId: newSlot.id,
      maximizedPaneId: null,
      ratios: { ...state.ratios, col: Math.abs(state.ratios.col - 0.5) < 0.005 ? 0.52 : state.ratios.col },
    };
  }

  // 三开拖入边缘 → 扩为 2×2 四开
  if (state.panes.length === 3) {
    const newSlot: PaneSlot = { id: nextFreePaneId(state.panes), target: source.target };
    const insertAt: number = zone === 'left' || zone === 'top' ? targetIdx : Math.min(3, targetIdx + 1);
    const nextPanes: PaneSlot[] = [...state.panes];
    nextPanes.splice(insertAt, 0, newSlot);
    return {
      ...state,
      mode: 'split-4',
      panes: nextPanes.slice(0, 4),
      focusedPaneId: newSlot.id,
      maximizedPaneId: null,
    };
  }

  // 四开已满：替换目标格
  const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot, i: number) => (i === targetIdx ? { ...p, target: source.target } : p));
  return { ...state, panes: nextPanes, focusedPaneId: targetPaneId, maximizedPaneId: null };
}

/** 直接关闭指定窗格并无损收缩剩余布局（4→3→2→1）；单屏下无操作 */
export function closePanePure(state: SplitLayoutState, paneId: string): SplitLayoutState {
  if (state.panes.length <= 1) return state;
  const idx: number = state.panes.findIndex((p: PaneSlot) => p.id === paneId);
  if (idx < 0) return state;
  const nextPanes: PaneSlot[] = state.panes.filter((p: PaneSlot) => p.id !== paneId);
  const nextMode: SplitMode = nextPanes.length <= 1
    ? 'single'
    : nextPanes.length === 2
      ? 'split-2'
      : state.mode === 'split-3-cols'
        ? 'split-3-cols'
        : 'split-3';
  const nextFocused: string = state.focusedPaneId === paneId
    ? nextPanes[Math.min(idx, nextPanes.length - 1)].id
    : state.focusedPaneId;
  const nextMax: string | null = state.maximizedPaneId === paneId || nextMode === 'single' ? null : state.maximizedPaneId;
  return {
    ...state,
    mode: nextMode,
    panes: nextPanes,
    focusedPaneId: nextFocused,
    maximizedPaneId: nextMax,
  };
}

/**
 * 关闭一个工作标签时同步处理分屏窗格：
 * - 若该标签未在任何窗格中展示：分屏布局原样不动；
 * - 若该标签正在某窗格展示：优先挑相邻的未上屏已开标签顺补进该窗格；
 * - 无任何未上屏标签可补时：若处于多窗格则自动收缩关闭该窗格（4→3→2→1），若处于单屏则回看板 `/`；
 * - 固定看板不经此入口关闭（永远保留）。
 */
export function closeTabAcrossPanesPure(
  state: SplitLayoutState,
  tabs: readonly WorkTab[],
  closing: WorkTab,
): { state: SplitLayoutState; nextTabs: WorkTab[] } {
  const closingId: string = tabId(closing);
  const oldIdx: number = tabs.findIndex((t: WorkTab) => tabId(t) === closingId);
  const nextTabs: WorkTab[] = oldIdx >= 0 ? tabs.filter((t: WorkTab) => tabId(t) !== closingId) : [...tabs];

  const paneIdx: number = state.panes.findIndex((p: PaneSlot) => paneTargetId(p.target) === closingId);
  if (paneIdx < 0) return { state, nextTabs };

  const pane: PaneSlot = state.panes[paneIdx];
  const shownIds = new Set<string>(state.panes.map((p: PaneSlot) => paneTargetId(p.target)));

  // 从原索引位置优先向右侧、再向左侧找最近的未上屏标签顺补
  let candidate: WorkTab | null = null;
  const anchor: number = oldIdx >= 0 ? Math.min(oldIdx, nextTabs.length) : 0;
  for (let offset = 0; offset < nextTabs.length; offset += 1) {
    const rightIdx: number = anchor + offset;
    if (rightIdx < nextTabs.length && !shownIds.has(tabId(nextTabs[rightIdx]))) {
      candidate = nextTabs[rightIdx];
      break;
    }
    const leftIdx: number = anchor - 1 - offset;
    if (leftIdx >= 0 && !shownIds.has(tabId(nextTabs[leftIdx]))) {
      candidate = nextTabs[leftIdx];
      break;
    }
  }

  if (candidate) {
    const nextTarget: PaneTarget = workTabToTarget(candidate);
    const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot) => (p.id === pane.id ? { ...p, target: nextTarget } : p));
    return { state: { ...state, panes: nextPanes }, nextTabs };
  }

  // 无未上屏候补：多窗格自动收缩关闭该格，单屏回看板
  if (state.panes.length > 1) {
    return { state: closePanePure(state, pane.id), nextTabs };
  }
  const nextPanes: PaneSlot[] = state.panes.map((p: PaneSlot) => (p.id === pane.id ? { ...p, target: { kind: 'board' } } : p));
  return { state: { ...state, panes: nextPanes, maximizedPaneId: null }, nextTabs };
}

/**
 * 批量关闭工作标签（关闭其他 / 关闭右侧 / 关闭全部）时同步处理全部在屏窗格：
 * - 先从标签栏移除 closingIds，再对所有命中的窗格优先用剩余未上屏标签顺补；
 * - 无候补可补的窗格自动收缩移除；若全部窗格都被移空则退回单屏看板，并清理失效 maximizedPaneId。
 */
export function closeBatchTabsAcrossPanesPure(
  state: SplitLayoutState,
  tabs: readonly WorkTab[],
  closingIds: ReadonlySet<string>,
): { state: SplitLayoutState; nextTabs: WorkTab[] } {
  if (!closingIds.size) return { state, nextTabs: [...tabs] };
  const nextTabs: WorkTab[] = tabs.filter((t: WorkTab) => !closingIds.has(tabId(t)));
  const affected: boolean = state.panes.some((p: PaneSlot) => closingIds.has(paneTargetId(p.target)));
  if (!affected) return { state, nextTabs };

  const usedIds = new Set<string>();
  for (const p of state.panes) {
    const id: string = paneTargetId(p.target);
    if (!closingIds.has(id)) usedIds.add(id);
  }
  const spare: WorkTab[] = nextTabs.filter((t: WorkTab) => !usedIds.has(tabId(t)));
  let spareIdx = 0;

  const keptPanes: PaneSlot[] = [];
  for (const p of state.panes) {
    const id: string = paneTargetId(p.target);
    if (!closingIds.has(id)) {
      keptPanes.push(p);
      continue;
    }
    const candidate: WorkTab | undefined = spare[spareIdx++];
    if (candidate) {
      usedIds.add(tabId(candidate));
      keptPanes.push({ ...p, target: workTabToTarget(candidate) });
    }
  }

  if (!keptPanes.length) {
    return {
      nextTabs,
      state: {
        ...state,
        mode: 'single',
        panes: [{ id: 'p1', target: { kind: 'board' } }],
        focusedPaneId: 'p1',
        maximizedPaneId: null,
      },
    };
  }

  const nextMode: SplitMode = keptPanes.length <= 1
    ? 'single'
    : keptPanes.length === 2
      ? 'split-2'
      : keptPanes.length === 3
        ? (state.mode === 'split-3-cols' ? 'split-3-cols' : 'split-3')
        : 'split-4';
  const nextFocused: string = keptPanes.some((p: PaneSlot) => p.id === state.focusedPaneId)
    ? state.focusedPaneId
    : keptPanes[0].id;
  const nextMax: string | null = nextMode === 'single'
    ? null
    : state.maximizedPaneId && keptPanes.some((p: PaneSlot) => p.id === state.maximizedPaneId)
      ? state.maximizedPaneId
      : null;

  return {
    nextTabs,
    state: {
      ...state,
      mode: nextMode,
      panes: keptPanes,
      focusedPaneId: nextFocused,
      maximizedPaneId: nextMax,
    },
  };
}

/** 汇总所有正在取回的归档话题 key（覆盖顶层路由、全部可见/后台分屏窗格与请求中集合），防止快照到达时误裁剪 */
export function collectFetchingTopicKeys(
  locPathname: string,
  locSearch: string,
  panes: readonly PaneSlot[],
  extraFetchingKeys?: ReadonlySet<string>,
): Set<string> | undefined {
  const out = new Set<string>();
  const isFetch = (s: string | undefined): boolean => Boolean(s && new URLSearchParams(s).get('fetch') === '1');
  const active: WorkTab | null = parseWorkRoute(locPathname);
  if (active?.type === 'topic' && isFetch(locSearch)) out.add(active.key);
  for (const p of panes) {
    if (p.target.kind === 'topic' && isFetch(p.target.search)) out.add(p.target.key);
  }
  if (extraFetchingKeys) {
    for (const k of extraFetchingKeys) {
      if (k) out.add(k);
    }
  }
  return out.size ? out : undefined;
}

/** 按空间几何方向在可见分屏窗格间切焦（Option + 方向键） */
export function moveFocusByDirectionPure(
  state: SplitLayoutState,
  dir: 'left' | 'right' | 'up' | 'down',
): SplitLayoutState {
  if (state.maximizedPaneId || state.mode === 'single' || state.panes.length <= 1) return state;
  const idx: number = state.panes.findIndex((p: PaneSlot) => p.id === state.focusedPaneId);
  if (idx < 0) return state;

  let nextIdx: number = idx;
  if (state.mode === 'split-2') {
    if (state.split2Dir === 'row') {
      if (dir === 'left' && idx === 1) nextIdx = 0;
      else if (dir === 'right' && idx === 0) nextIdx = 1;
    } else {
      if (dir === 'up' && idx === 1) nextIdx = 0;
      else if (dir === 'down' && idx === 0) nextIdx = 1;
    }
  } else if (state.mode === 'split-3-cols') {
    if (dir === 'left' && idx > 0) nextIdx = idx - 1;
    else if (dir === 'right' && idx < state.panes.length - 1) nextIdx = idx + 1;
  } else if (state.mode === 'split-3') {
    // 0: 左通高，1: 右上，2: 右下
    if (idx === 0 && dir === 'right') nextIdx = 1;
    else if (idx === 1 && dir === 'left') nextIdx = 0;
    else if (idx === 1 && dir === 'down') nextIdx = 2;
    else if (idx === 2 && dir === 'left') nextIdx = 0;
    else if (idx === 2 && dir === 'up') nextIdx = 1;
  } else if (state.mode === 'split-4') {
    // 0 TL, 1 TR, 2 BL, 3 BR
    if (dir === 'left' && idx % 2 === 1) nextIdx = idx - 1;
    else if (dir === 'right' && idx % 2 === 0 && idx + 1 < state.panes.length) nextIdx = idx + 1;
    else if (dir === 'up' && idx >= 2) nextIdx = idx - 2;
    else if (dir === 'down' && idx < 2 && idx + 2 < state.panes.length) nextIdx = idx + 2;
  }

  if (nextIdx === idx || !state.panes[nextIdx]) return state;
  return { ...state, focusedPaneId: state.panes[nextIdx].id };
}

export function toggleMaximizePanePure(state: SplitLayoutState, paneId?: string): SplitLayoutState {
  if (state.mode === 'single' || state.panes.length <= 1) return state;
  const target: string = paneId ?? state.focusedPaneId;
  if (!state.panes.some((p: PaneSlot) => p.id === target)) return state;
  const nextMax: string | null = state.maximizedPaneId === target ? null : target;
  return { ...state, focusedPaneId: target, maximizedPaneId: nextMax };
}

export function resetRatiosPure(state: SplitLayoutState): SplitLayoutState {
  return {
    ...state,
    ratios: {
      col: defaultColRatio(state.mode),
      row: 0.5,
      rowR: 0.5,
      cols3: [1 / 3, 1 / 3],
    },
  };
}

/** 快照到达后清理已不存在于服务端的话题或专项窗格（退回看板或收缩，绝不留死页） */
export function pruneSplitPanesPure(
  state: SplitLayoutState,
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
): SplitLayoutState {
  let changed = false;
  const seen = new Set<string>();
  const kept: PaneSlot[] = [];

  for (const p of state.panes) {
    let valid = true;
    if (p.target.kind === 'butler') valid = hasButler;
    else if (p.target.kind === 'activity') valid = true;
    else if (p.target.kind === 'app') valid = appKeys ? appKeys.has(p.target.key) : true;
    else if (p.target.kind === 'doc') valid = isDocKeyValid(p.target.key, topicKeys, projectKeys, keepTopicKeys);
    else if (p.target.kind === 'topic') valid = topicKeys.has(p.target.key) || Boolean(keepTopicKeys?.has(p.target.key));
    else if (p.target.kind === 'project') valid = projectKeys.has(p.target.key);
    if (!valid) {
      changed = true;
      continue;
    }
    const id: string = paneTargetId(p.target);
    if (seen.has(id)) {
      changed = true;
      continue;
    }
    seen.add(id);
    kept.push(p);
  }

  if (!changed) return state;
  if (!kept.length) {
    return {
      ...state,
      mode: 'single',
      panes: [{ id: 'p1', target: { kind: 'board' } }],
      focusedPaneId: 'p1',
      maximizedPaneId: null,
    };
  }
  const nextMode: SplitMode = kept.length <= 1
    ? 'single'
    : kept.length === 2
      ? 'split-2'
      : kept.length === 3
        ? (state.mode === 'split-3-cols' ? 'split-3-cols' : 'split-3')
        : 'split-4';
  const nextFocused: string = kept.some((p: PaneSlot) => p.id === state.focusedPaneId) ? state.focusedPaneId : kept[0].id;
  const nextMax: string | null = nextMode === 'single'
    ? null
    : state.maximizedPaneId && kept.some((p: PaneSlot) => p.id === state.maximizedPaneId)
      ? state.maximizedPaneId
      : null;
  return { ...state, mode: nextMode, panes: kept, focusedPaneId: nextFocused, maximizedPaneId: nextMax };
}

/** 匹配分屏专属快捷键（基于物理键码；输入框和输入法组字期间严格豁免；非 macOS 方向切焦改用 Alt+Shift+方向键，避免劫持浏览器 Alt+←/→ 后退前进） */
export function matchSplitShortcut(
  e: SplitShortcutKeyEvent,
  editing = false,
  mac = true,
): SplitShortcutAction | null {
  if (editing || isShortcutBlockedByIme(e)) return null;
  if (!e.altKey || e.ctrlKey || e.metaKey) return null;
  const code: string = e.code ?? '';

  if (e.shiftKey) {
    if (code === 'Digit1') return { type: 'mode', mode: 'single' };
    if (code === 'Digit2') return { type: 'mode', mode: 'split-2' };
    if (code === 'Digit3') return { type: 'mode', mode: 'split-3' };
    if (code === 'Digit4') return { type: 'mode', mode: 'split-4' };
    if (code === 'Enter' || code === 'NumpadEnter') return { type: 'toggle-maximize' };
    if (code === 'KeyW') return { type: 'close-pane' };
    if (!mac) {
      if (code === 'ArrowLeft') return { type: 'focus-dir', dir: 'left' };
      if (code === 'ArrowRight') return { type: 'focus-dir', dir: 'right' };
      if (code === 'ArrowUp') return { type: 'focus-dir', dir: 'up' };
      if (code === 'ArrowDown') return { type: 'focus-dir', dir: 'down' };
    }
    return null;
  }

  if (code === 'Backslash') return { type: 'toggle-split-2' };
  if (mac) {
    if (code === 'ArrowLeft') return { type: 'focus-dir', dir: 'left' };
    if (code === 'ArrowRight') return { type: 'focus-dir', dir: 'right' };
    if (code === 'ArrowUp') return { type: 'focus-dir', dir: 'up' };
    if (code === 'ArrowDown') return { type: 'focus-dir', dir: 'down' };
  }
  return null;
}

/* ---------- 序列化与双层持久化 ---------- */

function parseRatios(raw: unknown): SplitRatios {
  if (!raw || typeof raw !== 'object') return { ...DEFAULT_RATIOS, cols3: [...DEFAULT_RATIOS.cols3] as [number, number] };
  const r = raw as Partial<SplitRatios>;
  const col: number = typeof r.col === 'number' && Number.isFinite(r.col) ? Math.max(RATIO_MIN, Math.min(RATIO_MAX, r.col)) : 0.5;
  const row: number = typeof r.row === 'number' && Number.isFinite(r.row) ? Math.max(RATIO_MIN, Math.min(RATIO_MAX, r.row)) : 0.5;
  const rowR: number = typeof r.rowR === 'number' && Number.isFinite(r.rowR) ? Math.max(RATIO_MIN, Math.min(RATIO_MAX, r.rowR)) : 0.5;
  const c3: [number, number] = Array.isArray(r.cols3) && r.cols3.length === 2
    ? clampCols3(Number(r.cols3[0]), Number(r.cols3[1]), 1200)
    : [1 / 3, 1 / 3];
  return { col, row, rowR, cols3: c3 };
}

export function parseTargetObj(raw: unknown): PaneTarget | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = raw as Record<string, unknown>;
  const rawSearch: string = typeof o.search === 'string' ? normalizeSearch(o.search) : '';
  const rawHash: string = typeof o.hash === 'string' ? normalizeHash(o.hash) : '';
  const extras: { search?: string; hash?: string } = {
    ...(rawSearch ? { search: rawSearch } : {}),
    ...(rawHash ? { hash: rawHash } : {}),
  };
  if (o.kind === 'board') return { kind: 'board' };
  if (o.kind === 'butler') return { kind: 'butler', ...extras };
  if (o.kind === 'activity') return { kind: 'activity', ...extras };
  if (o.kind === 'topic' && typeof o.key === 'string' && o.key) {
    return { kind: 'topic', key: o.key, ...extras };
  }
  if (o.kind === 'project' && typeof o.key === 'string' && o.key) {
    return typeof o.sub === 'string' && o.sub
      ? { kind: 'project', key: o.key, sub: o.sub, ...extras }
      : { kind: 'project', key: o.key, ...extras };
  }
  if (o.kind === 'app' && typeof o.key === 'string' && o.key) {
    return { kind: 'app', key: o.key, ...extras };
  }
  if (o.kind === 'doc' && typeof o.key === 'string' && parseDocKey(o.key)) {
    return { kind: 'doc', key: o.key, ...extras };
  }
  return null;
}

export function parseStoredSplitState(raw: string | null): SplitLayoutState | null {
  if (!raw) return null;
  try {
    const o = JSON.parse(raw) as Partial<SplitLayoutState> | null;
    if (!o || typeof o !== 'object') return null;
    const mode: SplitMode = o.mode === 'split-2' || o.mode === 'split-3' || o.mode === 'split-3-cols' || o.mode === 'split-4'
      ? o.mode
      : 'single';
    const split2Dir: Split2Dir = o.split2Dir === 'col' ? 'col' : 'row';
    const rawPanes: unknown[] = Array.isArray(o.panes) ? o.panes : [];
    const seenIds = new Set<string>();
    const seenTargets = new Set<string>();
    const panes: PaneSlot[] = [];
    for (const item of rawPanes) {
      if (!item || typeof item !== 'object') continue;
      const id = (item as { id?: unknown }).id;
      const target = parseTargetObj((item as { target?: unknown }).target);
      if (typeof id !== 'string' || !id || seenIds.has(id) || !target) continue;
      const tid: string = paneTargetId(target);
      if (seenTargets.has(tid)) continue;
      seenIds.add(id);
      seenTargets.add(tid);
      panes.push({ id, target });
      if (panes.length >= 4) break;
    }
    if (!panes.length) return null;
    const count: number = Math.min(modePaneCount(mode), panes.length);
    const trimmed: PaneSlot[] = panes.slice(0, count);
    const resolvedMode: SplitMode = trimmed.length <= 1
      ? 'single'
      : trimmed.length === 2
        ? 'split-2'
        : trimmed.length === 3
          ? (mode === 'split-3-cols' ? 'split-3-cols' : 'split-3')
          : 'split-4';
    const focusedPaneId: string = typeof o.focusedPaneId === 'string' && trimmed.some((p: PaneSlot) => p.id === o.focusedPaneId)
      ? o.focusedPaneId
      : trimmed[0].id;
    const maximizedPaneId: string | null = resolvedMode === 'single'
      ? null
      : typeof o.maximizedPaneId === 'string' && trimmed.some((p: PaneSlot) => p.id === o.maximizedPaneId)
        ? o.maximizedPaneId
        : null;
    return {
      mode: resolvedMode,
      split2Dir,
      panes: trimmed,
      focusedPaneId,
      maximizedPaneId,
      ratios: parseRatios(o.ratios),
      flashPaneId: null,
      flashSeq: 0,
    };
  } catch {
    return null;
  }
}

export function parseStoredSplitPref(raw: string | null): SplitPref | null {
  if (!raw) return null;
  try {
    const o = JSON.parse(raw) as Partial<SplitPref> | null;
    if (!o || typeof o !== 'object') return null;
    const lastSplitMode: Exclude<SplitMode, 'single'> = o.lastSplitMode === 'split-3' || o.lastSplitMode === 'split-3-cols' || o.lastSplitMode === 'split-4'
      ? o.lastSplitMode
      : 'split-2';
    const split2Dir: Split2Dir = o.split2Dir === 'col' ? 'col' : 'row';
    return { lastSplitMode, split2Dir, ratios: parseRatios(o.ratios) };
  } catch {
    return null;
  }
}

/* ---------- 运行时 Store ---------- */

function loadInitialState(): SplitLayoutState {
  if (typeof window === 'undefined') return createInitialSplitState();
  try {
    const fromSession: SplitLayoutState | null = parseStoredSplitState(window.sessionStorage.getItem(SPLIT_SESSION_KEY));
    if (fromSession) return fromSession;
    const pref: SplitPref | null = parseStoredSplitPref(window.localStorage.getItem(SPLIT_PREF_KEY));
    const curTarget: PaneTarget = parsePaneTarget(window.location.pathname, window.location.search, window.location.hash) ?? { kind: 'board' };
    const base: SplitLayoutState = createInitialSplitState(curTarget);
    if (pref) {
      return { ...base, split2Dir: pref.split2Dir, ratios: pref.ratios };
    }
    return base;
  } catch {
    return createInitialSplitState();
  }
}

let splitState: SplitLayoutState = loadInitialState();
const listeners = new Set<() => void>();
let flashTimer = 0;

const SPLIT_STORAGE_FLUSH_MS = 120;
let splitDirty = false;
let splitFlushTimer: ReturnType<typeof setTimeout> | null = null;
let splitFlushUnloadBound = false;

/** 立即将挂起的分屏状态与偏好写入 WebStorage（页面隐藏/卸载与单测调用） */
export function flushSplitStorage(): void {
  if (splitFlushTimer !== null) {
    if (typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
      window.clearTimeout(splitFlushTimer as unknown as number);
    } else {
      clearTimeout(splitFlushTimer);
    }
    splitFlushTimer = null;
  }
  if (!splitDirty) return;
  splitDirty = false;
  if (typeof window === 'undefined') return;
  const next: SplitLayoutState = splitState;
  try {
    const payload = {
      mode: next.mode,
      split2Dir: next.split2Dir,
      panes: next.panes,
      focusedPaneId: next.focusedPaneId,
      maximizedPaneId: next.maximizedPaneId,
      ratios: next.ratios,
    };
    window.sessionStorage.setItem(SPLIT_SESSION_KEY, JSON.stringify(payload));
    if (next.mode !== 'single') {
      const pref: SplitPref = {
        lastSplitMode: next.mode,
        split2Dir: next.split2Dir,
        ratios: next.ratios,
      };
      window.localStorage.setItem(SPLIT_PREF_KEY, JSON.stringify(pref));
    }
  } catch {
    /* 存储受限时静默降级 */
  }
}

function scheduleSplitFlush(): void {
  if (typeof window === 'undefined') return;
  if (!splitFlushUnloadBound && typeof window.addEventListener === 'function') {
    splitFlushUnloadBound = true;
    window.addEventListener('pagehide', flushSplitStorage);
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushSplitStorage();
      });
    }
  }
  if (splitFlushTimer !== null) return;
  splitFlushTimer = window.setTimeout(flushSplitStorage, SPLIT_STORAGE_FLUSH_MS) as unknown as ReturnType<typeof setTimeout>;
}

function persist(_next: SplitLayoutState): void {
  splitDirty = true;
  scheduleSplitFlush();
}

function commit(next: SplitLayoutState): SplitLayoutState {
  if (next === splitState) return splitState;
  const flashChanged: boolean = next.flashSeq !== splitState.flashSeq && Boolean(next.flashPaneId);
  splitState = next;
  persist(splitState);
  listeners.forEach((fn: () => void) => fn());
  if (flashChanged && typeof window !== 'undefined') {
    if (flashTimer) window.clearTimeout(flashTimer);
    const seq: number = splitState.flashSeq;
    flashTimer = window.setTimeout(() => {
      flashTimer = 0;
      if (splitState.flashSeq === seq && splitState.flashPaneId) {
        splitState = { ...splitState, flashPaneId: null };
        listeners.forEach((fn: () => void) => fn());
      }
    }, 620);
  }
  return splitState;
}

export const getSplitState = (): SplitLayoutState => splitState;

export function useSplitLayout(): SplitLayoutState {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => splitState,
    () => splitState,
  );
}

export function focusSplitPane(paneId: string, opts: { flash?: boolean } = {}): SplitLayoutState {
  if (!splitState.panes.some((p: PaneSlot) => p.id === paneId)) return splitState;
  if (splitState.focusedPaneId === paneId && !opts.flash) return splitState;
  return commit({
    ...splitState,
    focusedPaneId: paneId,
    maximizedPaneId: splitState.maximizedPaneId && splitState.maximizedPaneId !== paneId ? null : splitState.maximizedPaneId,
    flashPaneId: opts.flash ? paneId : splitState.flashPaneId,
    flashSeq: opts.flash ? splitState.flashSeq + 1 : splitState.flashSeq,
  });
}

export function setSplitMode(
  mode: SplitMode,
  workTabs: readonly WorkTab[],
  snap: SnapshotResponse | undefined,
  opts: { split2Dir?: Split2Dir; live?: boolean } = {},
): SplitLayoutState {
  return commit(setSplitModePure(splitState, mode, workTabs, snap, opts));
}

export function smartRefillOtherPanes(
  workTabs: readonly WorkTab[],
  snap: SnapshotResponse | undefined,
  live = true,
): SplitLayoutState {
  return commit(smartRefillOtherPanesPure(splitState, workTabs, snap, live));
}

export function openTargetInPane(
  target: PaneTarget,
  opts: { paneId?: string; flashIfAlreadyOpen?: boolean; preserveFocus?: boolean } = {},
): { state: SplitLayoutState; focusedExisting: boolean } {
  const res = openInPanePure(splitState, target, opts);
  return { state: commit(res.state), focusedExisting: res.focusedExisting };
}

export function openTargetInNewSplit(target: PaneTarget): SplitLayoutState {
  return commit(openInNewSplitPure(splitState, target));
}

export function dockTargetToPane(
  source: { target: PaneTarget; fromPaneId?: string },
  targetPaneId: string,
  zone: DropZone,
): SplitLayoutState {
  return commit(dockTargetToPanePure(splitState, source, targetPaneId, zone));
}

export function closeSplitPane(paneId: string): SplitLayoutState {
  return commit(closePanePure(splitState, paneId));
}

export function syncCloseTabToSplit(tabs: readonly WorkTab[], closing: WorkTab): { state: SplitLayoutState; nextTabs: WorkTab[] } {
  const res = closeTabAcrossPanesPure(splitState, tabs, closing);
  return { state: commit(res.state), nextTabs: res.nextTabs };
}

export function syncCloseBatchTabsToSplit(tabs: readonly WorkTab[], closingIds: ReadonlySet<string>): { state: SplitLayoutState; nextTabs: WorkTab[] } {
  const res = closeBatchTabsAcrossPanesPure(splitState, tabs, closingIds);
  return { state: commit(res.state), nextTabs: res.nextTabs };
}

export function moveFocusByDirection(dir: 'left' | 'right' | 'up' | 'down'): SplitLayoutState {
  return commit(moveFocusByDirectionPure(splitState, dir));
}

export function toggleMaximizeSplitPane(paneId?: string): SplitLayoutState {
  return commit(toggleMaximizePanePure(splitState, paneId));
}

export function updateSplitRatios(patch: Partial<SplitRatios>): SplitLayoutState {
  return commit({
    ...splitState,
    ratios: {
      ...splitState.ratios,
      ...patch,
      cols3: patch.cols3 ? [...patch.cols3] as [number, number] : splitState.ratios.cols3,
    },
  });
}

export function resetSplitRatios(): SplitLayoutState {
  return commit(resetRatiosPure(splitState));
}

export function pruneSplitPanes(
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
): SplitLayoutState {
  return commit(pruneSplitPanesPure(splitState, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys));
}

/** 外部路由（浏览器前进后退、地址栏深链、首次进入）向聚焦格同步，不清空其余分屏格 */
export function syncExternalUrlToSplit(pathname: string, search = '', hash = ''): SplitLayoutState {
  if (isSettingsPath(pathname)) return splitState;
  const parsed: PaneTarget | null = parsePaneTarget(pathname, search, hash);
  if (!parsed) return splitState;
  const focused: PaneSlot = focusedPaneOf(splitState);
  if (paneTargetPath(focused.target) === paneTargetPath(parsed)) return splitState;
  const res = openInPanePure(splitState, parsed, { flashIfAlreadyOpen: true });
  return commit(res.state);
}

/* ---------- 拖拽停靠实时态（供顶签 / 侧栏 / 窗格手柄共享） ---------- */

export interface SplitDragSession {
  target: PaneTarget;
  label: string;
  fromPaneId?: string;
  hoverPaneId: string | null;
  hoverZone: DropZone | null;
  clientX: number;
  clientY: number;
}

let dragSession: SplitDragSession | null = null;
const dragListeners = new Set<() => void>();

export function setSplitDrag(next: SplitDragSession | null): void {
  if (
    dragSession === next
    || (
      dragSession && next
      && dragSession.hoverPaneId === next.hoverPaneId
      && dragSession.hoverZone === next.hoverZone
      && Math.abs(dragSession.clientX - next.clientX) < 1
      && Math.abs(dragSession.clientY - next.clientY) < 1
      && dragSession.fromPaneId === next.fromPaneId
      && paneTargetId(dragSession.target) === paneTargetId(next.target)
    )
  ) return;
  dragSession = next;
  dragListeners.forEach((fn: () => void) => fn());
}

export const getSplitDrag = (): SplitDragSession | null => dragSession;

export function useSplitDrag(): SplitDragSession | null {
  return useSyncExternalStore(
    (cb: () => void) => {
      dragListeners.add(cb);
      return () => dragListeners.delete(cb);
    },
    () => dragSession,
    () => null,
  );
}

/** 根据指针坐标在页面可见窗格中查找悬停命中的窗格与 28% 边缘停靠区 */
export function hitTestSplitPane(clientX: number, clientY: number): { paneId: string; zone: DropZone } | null {
  if (typeof document === 'undefined') return null;
  const nodes: NodeListOf<HTMLElement> = document.querySelectorAll<HTMLElement>('.sp-stage > .kp[data-pane-id]:not(.kp-off)');
  for (const el of nodes) {
    const rect: DOMRect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
      const paneId: string | undefined = el.dataset.paneId;
      if (paneId) {
        return { paneId, zone: resolveDropZone(clientX, clientY, rect) };
      }
    }
  }
  return null;
}

/** 把目标路径还原回工作标签（若适用）供打开时自动入顶栏 */
export const targetWorkTabPath = (target: PaneTarget): string => {
  const tab: WorkTab | null = targetToWorkTab(target);
  return tab ? tabPath(tab) : '/';
};

export const isSplittableRoute = (pathname: string): boolean => parsePaneTarget(pathname) !== null;

/** 换了聚焦格以后地址该去哪：在分屏页上跟成聚焦格的地址（已经一样就返回 null 不动）。
 * 停在搜索、新话题、话题列表这类不进分屏的页面时：leave 为真（点在屏的标签、⌥数字切签）就离开这一页去聚焦格，
 * 否则只换聚焦格、地址不动，用户看到的就是“点了没反应”；leave 为假（关签、改布局）留在原页 */
export function paneFocusUrl(
  loc: { pathname: string; search: string; hash: string },
  next: SplitLayoutState,
  leave: boolean,
): string | null {
  const target: PaneTarget = focusedPaneOf(next).target;
  const url: string = paneTargetPath(target);
  if (!isSplittableRoute(loc.pathname)) return leave ? url : null;
  const cur: string = paneTargetHash(target) ? `${loc.pathname}${loc.search}${loc.hash}` : `${loc.pathname}${loc.search}`;
  return url === cur ? null : url;
}

/** 解析快捷键（特别是 Option/Alt+W）当前命中的工作标签 ID：
 *  分屏态优先取事件/焦点所在的可见窗格，其次取 focusedPaneId 对应窗格（看板窗格返回空串不关闭）；
 *  单屏态或非分屏页（/new、/search、/settings）回退到当前路由对应的工作标签。 */
export function resolveShortcutActiveTabId(opts: {
  pathname: string;
  inSplitView: boolean;
  visiblePanes: readonly PaneSlot[];
  focusedPaneId: string;
  targetPaneId?: string | null;
}): string {
  if (opts.inSplitView && isSplittableRoute(opts.pathname) && opts.visiblePanes.length > 0) {
    const byTarget: PaneSlot | undefined = opts.targetPaneId
      ? opts.visiblePanes.find((p: PaneSlot) => p.id === opts.targetPaneId)
      : undefined;
    const pane: PaneSlot = byTarget
      ?? opts.visiblePanes.find((p: PaneSlot) => p.id === opts.focusedPaneId)
      ?? opts.visiblePanes[0];
    if (pane.target.kind === 'board') return '';
    return paneTargetId(pane.target);
  }
  const routeTab: WorkTab | null = parseWorkRoute(opts.pathname);
  return routeTab ? tabId(routeTab) : '';
}

/* ---------- 视口/舞台尺寸共享态（不改 WorkTabBar / SideArea 组件签名） ---------- */

interface SplitViewportMetrics {
  viewportWidth: number;
  stageWidth: number;
}

let viewportMetrics: SplitViewportMetrics = {
  viewportWidth: typeof window !== 'undefined' ? window.innerWidth : 1440,
  stageWidth: typeof window !== 'undefined' ? Math.max(0, window.innerWidth - 260) : 1180,
};
const viewportListeners = new Set<() => void>();

export function setSplitViewport(viewportWidth: number, stageWidth: number): void {
  if (viewportMetrics.viewportWidth === viewportWidth && viewportMetrics.stageWidth === stageWidth) return;
  viewportMetrics = { viewportWidth, stageWidth };
  viewportListeners.forEach((fn: () => void) => fn());
}

export function useSplitViewport(): SplitViewportMetrics {
  return useSyncExternalStore(
    (cb: () => void) => {
      viewportListeners.add(cb);
      return () => viewportListeners.delete(cb);
    },
    () => viewportMetrics,
    () => viewportMetrics,
  );
}

/* ---------- 侧栏 HTML5 拖向分屏舞台的跨区暂存 ---------- */

let pendingHtmlDrag: { target: PaneTarget; label: string } | null = null;

export function setPendingHtmlDrag(next: { target: PaneTarget; label: string } | null): void {
  pendingHtmlDrag = next;
}

export const getPendingHtmlDrag = (): { target: PaneTarget; label: string } | null => pendingHtmlDrag;

export interface PaneMoreCapsInput {
  kind: PaneTarget['kind'];
  hasTarget?: boolean;
  hasHeadAction?: boolean;
  hasDrawer?: boolean;
  hasNote?: boolean;
  canPin?: boolean;
  canRename?: boolean;
  canOpenProject?: boolean;
  hasFeishuUrl?: boolean;
  canNewTopic?: boolean;
  canAvatar?: boolean;
  hasProjectOps?: boolean;
  hasMembers?: boolean;
  hasSession?: boolean;
  canCopyLink?: boolean;
}

export interface PaneMoreCaps {
  showButton: boolean;
  items: readonly string[];
}

/** 分屏 36px 窗格头「⋯」更多菜单能力判定（纯函数，无 React/Hook 依赖，供组件与单测共用） */
export function paneMoreCapabilities(input: PaneMoreCapsInput): PaneMoreCaps {
  if (input.kind === 'board') return { showButton: false, items: [] };
  if (input.kind !== 'butler' && input.kind !== 'activity' && input.hasTarget === false) return { showButton: false, items: [] };
  const items: string[] = [];
  if (input.kind === 'topic') {
    if (input.hasHeadAction) items.push('headAction');
    if (input.hasDrawer) items.push('drawer');
    if (input.hasNote) items.push('note');
    if (input.canPin) items.push('pin');
    if (input.canRename) items.push('rename');
    if (input.canOpenProject) items.push('toProject');
    if (input.hasFeishuUrl) items.push('openFeishu');
    if (input.hasSession) items.push('session');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'project') {
    if (input.hasNote) items.push('note');
    if (input.canNewTopic) items.push('newTopic');
    if (input.canRename) items.push('rename');
    if (input.canAvatar) items.push('avatar');
    if (input.hasSession) items.push('session');
    if (input.hasProjectOps) items.push('projectOps');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'app') {
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'doc') {
    if (input.hasFeishuUrl) items.push('openFeishu');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.hasMembers) items.push('members');
  if (input.canNewTopic) items.push('newTopic');
  if (input.hasSession) items.push('session');
  if (input.canCopyLink) items.push('copyLink');
  return { showButton: items.length > 0, items };
}

/** 计算角色为 menu 的浮层菜单键盘漫游目标索引（支持 ArrowDown / ArrowUp / Home / End 循环切换） */
export function nextMenuFocusIndex(current: number, count: number, key: string): number | null {
  if (count <= 0) return null;
  if (key === 'ArrowDown') return current < 0 ? 0 : (current + 1) % count;
  if (key === 'ArrowUp') return current <= 0 ? count - 1 : current - 1;
  if (key === 'Home') return 0;
  if (key === 'End') return count - 1;
  return null;
}

export { parseWorkRoute };
