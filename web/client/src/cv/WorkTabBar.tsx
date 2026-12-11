/** 方案 1 主区顶部多话题 / 多专项工作标签栏：支持常驻挂起、图标与右键菜单、双击关闭、滚轮横滑、指针拖拽排序与快捷键。 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Activity, FileText, Folder, LayoutDashboard, LayoutTemplate, MoreHorizontal, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useSettings, useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { cancelPendingGo, clearIntent, intentProps } from '@client/src/lib/navIntent';
import { followPointer, type PointerEndReason, type PointerSession } from '@client/src/lib/pointerSession';
import { getFetchingTopicKeys } from './ArchiveFetch';
import { Dot } from './ui';
import { parseDocKey, resolveDocDisplayMeta } from './docRoute';
import { getArtifactMeta, useDocCacheVersion } from './docCache';
import { getCanvasMeta } from './canvasStore';
import { ArtifactFileIcon } from './ArtifactIcon';
import { useNoteStore } from './noteStore';
import { pluginsSupported } from './plugins';
import { collectWorkbenchApps, type WorkbenchAppItem } from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { isQuickSwitchOpen } from './QuickSwitch';
import { groupTag } from './groups';
import { type ToneKey } from './lib';
import { openQuestionKeys, selectTopicView } from './topicSelectors';
import { anchorPop, type AnchorPopBox, type RectBox } from './popPlace';
import { portalRoot } from './useFloatingPop';
import {
  closeAllWorkTabs,
  closeOtherWorkTabs,
  closeRightWorkTabs,
  closeWorkTab,
  isEditableElement,
  isInModalOverlay,
  isMacPlatform,
  isSettingsPath,
  isShortcutBlockedByIme,
  isTabHintTrigger,
  matchTabShortcut,
  mightBeWorkBarShortcut,
  parseWorkRoute,
  pruneWorkTabs,
  reorderWorkTabs,
  replaceWorkTabs,
  shouldHealStaleComposing,
  tabId,
  tabPath,
  tabShortcutBadge,
  tabShortcutHint,
  useWorkTabs,
  type WorkTab,
} from './workTabs';
import {
  closeSplitPane,
  collectFetchingTopicKeys,
  focusSplitPane,
  isSplittableRoute,
  matchSplitShortcut,
  MIN_SPLIT_VIEWPORT_W,
  moveFocusByDirection,
  moveFocusByDirectionPure,
  paneTargetId,
  paneFocusUrl,
  resolveShortcutActiveTabId,
  setSplitMode,
  syncCloseBatchTabsToSplit,
  syncCloseTabToSplit,
  toggleMaximizeSplitPane,
  useSplitLayout,
  useSplitViewport,
  visiblePanesOf,
  workTabToTarget,
  type PaneSlot,
  type SplitLayoutState,
} from './splitLayout';
import { SplitSwitcher, startSplitPointerDrag } from './SplitChrome';

type TabMenuState =
  | { kind: 'bar'; trigger: RectBox }
  | { kind: 'tab'; tab: WorkTab; trigger: RectBox };

interface DragState {
  id: string;
  dx: number;
}

const DRAG_THRESHOLD = 6;
const SYNC_HINT_DELAY_MS = 250;

export const WorkTabBar: React.FC = () => {
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const live: boolean = tier === 'live';
  const ops = useSettings().data?.data?.ops;
  const pluginsIdx = usePluginsIndex(pluginsSupported(ops), false);
  const { appMap, appKeys } = useMemo(() => {
    const idxData = pluginsIdx.data?.data;
    if (!idxData) return { appMap: new Map<string, WorkbenchAppItem>(), appKeys: undefined as ReadonlySet<string> | undefined };
    const list: WorkbenchAppItem[] = collectWorkbenchApps(idxData, { includeInboxSource: true });
    const m = new Map<string, WorkbenchAppItem>();
    for (const a of list) m.set(a.key, a);
    return { appMap: m, appKeys: new Set<string>(m.keys()) };
  }, [pluginsIdx.data?.data]);
  const [showSyncHint, setShowSyncHint] = useState<boolean>(false);
  useEffect(() => {
    if (live || !snap) {
      setShowSyncHint(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setShowSyncHint(true), SYNC_HINT_DELAY_MS);
    return () => window.clearTimeout(id);
  }, [live, snap]);
  const tabs: readonly WorkTab[] = useWorkTabs();
  const noteEntries = useNoteStore((s) => s.entries);
  useDocCacheVersion();
  const split: SplitLayoutState = useSplitLayout();
  const { viewportWidth, stageWidth } = useSplitViewport();
  const barRef = useRef<HTMLDivElement>(null);
  const stripRef = useRef<HTMLDivElement>(null);
  const menuBtnRef = useRef<HTMLButtonElement>(null);
  const menuPopRef = useRef<HTMLDivElement>(null);

  const [menu, setMenu] = useState<TabMenuState | null>(null);
  const [fade, setFade] = useState<{ left: boolean; right: boolean }>({ left: false, right: false });
  const [drag, setDrag] = useState<DragState | null>(null);
  const [altHeld, setAltHeld] = useState<boolean>(false);

  // 拖拽真换了位或拖进了分屏：拦下松手后那一下 click（只是按下时手抖几像素、没换位的照常算点击）
  const suppressClickRef = useRef<boolean>(false);
  // 正在进行的那次拖拽怎么取消：卸载时收掉，不留 window 监听和停靠浮层
  const dragCancelRef = useRef<(() => void) | null>(null);
  useEffect(() => () => dragCancelRef.current?.(), []);
  // 捕获阶段追踪输入法真实组字期（区分正在拼字候选 vs 中文输入法空闲态触发的 keyCode 229）
  const composingRef = useRef<boolean>(false);
  // Option+W 关签后极短窗口内拦截残余 '∑' 的 beforeinput 守护（组件级引用，避免随 tabs 重渲染提前撤销）
  const sigmaGuardCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    const onStart = (): void => { composingRef.current = true; };
    const onEnd = (): void => { composingRef.current = false; };
    const onVis = (): void => {
      if (document.visibilityState !== 'visible') composingRef.current = false;
    };
    window.addEventListener('compositionstart', onStart, true);
    window.addEventListener('compositionend', onEnd, true);
    window.addEventListener('blur', onEnd);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      composingRef.current = false;
      sigmaGuardCleanupRef.current?.();
      window.removeEventListener('compositionstart', onStart, true);
      window.removeEventListener('compositionend', onEnd, true);
      window.removeEventListener('blur', onEnd);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, []);

  // 快照就绪后，清理已经不存在的话题或专项标签（useSnapshot 已叠加 pendingOps 中的改名等意图）
  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of snap?.topics ?? []) m.set(t.key, t);
    return m;
  }, [snap?.topics]);

  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of snap?.projects ?? []) m.set(p.key, p);
    return m;
  }, [snap?.projects]);

  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);

  const active: WorkTab | null = parseWorkRoute(loc.pathname);
  const activeId: string = active ? tabId(active) : '';

  const visiblePanes: PaneSlot[] = useMemo(() => visiblePanesOf(split, viewportWidth), [split, viewportWidth]);
  const inSplitView: boolean = visiblePanes.length > 1;
  const paneBadgeMap = useMemo(() => {
    const m = new Map<string, { paneId: string; index: number; focused: boolean }>();
    if (!inSplitView) return m;
    visiblePanes.forEach((p: PaneSlot, idx: number) => {
      m.set(paneTargetId(p.target), { paneId: p.id, index: idx + 1, focused: p.id === split.focusedPaneId });
    });
    return m;
  }, [inSplitView, visiblePanes, split.focusedPaneId]);

  const syncSplitUrl = useCallback((next: SplitLayoutState, replace = false): void => {
    const nextUrl: string | null = paneFocusUrl({ pathname: loc.pathname, search: loc.search, hash: loc.hash }, next, false);
    if (nextUrl) void nav(nextUrl, replace ? { replace: true } : undefined);
  }, [loc.pathname, loc.search, loc.hash, nav]);

  // 点在屏的标签：换聚焦格并跟上地址；停在搜索、新话题这类不进分屏的页面时离开这一页（push，后退还能回来）
  const focusInScreenPane = useCallback((paneId: string): void => {
    cancelPendingGo();
    clearIntent();
    const next: SplitLayoutState = focusSplitPane(paneId, { flash: paneId !== split.focusedPaneId });
    const nextUrl: string | null = paneFocusUrl({ pathname: loc.pathname, search: loc.search, hash: loc.hash }, next, true);
    if (nextUrl) void nav(nextUrl, isSplittableRoute(loc.pathname) ? { replace: true } : undefined);
  }, [split.focusedPaneId, loc.pathname, loc.search, loc.hash, nav]);

  const closeTabSynced = useCallback((tb: WorkTab): void => {
    if (split.mode !== 'single' || split.panes.length > 1) {
      const res = syncCloseTabToSplit(tabs, tb);
      replaceWorkTabs(res.nextTabs);
      syncSplitUrl(res.state, true);
      return;
    }
    const next: string | null = closeWorkTab(tb, loc.pathname);
    if (next) void nav(next);
  }, [split.mode, split.panes.length, tabs, loc.pathname, nav, syncSplitUrl]);

  const closeBatchTabsSynced = useCallback((closingIds: ReadonlySet<string>, fallbackSingle: () => string | null): void => {
    if (split.mode !== 'single' || split.panes.length > 1) {
      const res = syncCloseBatchTabsToSplit(tabs, closingIds);
      replaceWorkTabs(res.nextTabs);
      syncSplitUrl(res.state, true);
      return;
    }
    const next: string | null = fallbackSingle();
    if (next) void nav(next);
  }, [split.mode, split.panes.length, tabs, nav, syncSplitUrl]);

  // 只在收到线上快照后再清理失效标签：冷启动本地缓存只保留部分话题，拿缓存裁剪会误删仍在的工作标签；豁免顶层与全部非聚焦分屏格中 ?fetch=1 取回中的归档话题
  useEffect(() => {
    if (!live || !snap || (!snap.topics.length && !snap.projects.length)) return;
    const keep: ReadonlySet<string> | undefined = collectFetchingTopicKeys(
      loc.pathname,
      loc.search,
      split.panes,
      getFetchingTopicKeys(),
    );
    pruneWorkTabs(new Set(topicMap.keys()), new Set(projectMap.keys()), keep, Boolean(snap.butler_key), appKeys);
  }, [live, snap, topicMap, projectMap, appKeys, loc.pathname, loc.search, split.panes]);

  const mac: boolean = useMemo(() => isMacPlatform(), []);

  // 按住 Option/Alt 显示 +1..+9 角标：松键、失焦、切标签页或松开 Option 后的点击立刻清掉，杜绝 Alt+Tab 切窗卡死；Cmd/组字态不显示。
  // 按着 Option 的点击（Option+点标签分屏打开）不清：角标一收标签就变窄左移，松手落到别的元素上，这一下点击就落空了
  useEffect(() => {
    if (isSettingsPath(loc.pathname) || !tabs.length) {
      setAltHeld(false);
      return undefined;
    }
    const clear = (): void => setAltHeld(false);
    const clearUnlessAlt = (e: PointerEvent): void => {
      if (!e.altKey) setAltHeld(false);
    };
    const onDown = (e: KeyboardEvent): void => {
      if (shouldHealStaleComposing(e, composingRef.current)) composingRef.current = false;
      if (e.ctrlKey || e.metaKey || e.shiftKey) {
        setAltHeld(false);
        return;
      }
      if (!e.altKey && e.key !== 'Alt') return;
      if (isShortcutBlockedByIme(e, composingRef.current)) {
        setAltHeld(false);
        return;
      }
      const editing: boolean = isEditableElement(e.target) || isEditableElement(document.activeElement);
      if (editing) {
        setAltHeld(false);
        return;
      }
      const inOverlay: boolean = isInModalOverlay(e.target, document) || isInModalOverlay(document.activeElement);
      if (inOverlay) {
        setAltHeld(false);
        return;
      }
      if (isTabHintTrigger(e, editing)) setAltHeld(true);
    };
    const onUp = (e: KeyboardEvent): void => {
      if (e.key === 'Alt' || !e.altKey) setAltHeld(false);
    };
    const onVis = (): void => {
      if (document.visibilityState !== 'visible') setAltHeld(false);
    };
    window.addEventListener('keydown', onDown);
    window.addEventListener('keyup', onUp);
    window.addEventListener('blur', clear);
    window.addEventListener('pointerdown', clearUnlessAlt, true);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.removeEventListener('keydown', onDown);
      window.removeEventListener('keyup', onUp);
      window.removeEventListener('blur', clear);
      window.removeEventListener('pointerdown', clearUnlessAlt, true);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [loc.pathname, tabs.length]);

  // 路由切换后收起角标（例如按完 ⌥2 切页）
  useEffect(() => {
    setAltHeld(false);
  }, [loc.pathname]);

  // 类浏览器快捷键与分屏快捷键（全部基于物理键码；Option+W 与 macOS Control+W 在普通输入框聚焦时关闭当前工作签，弹层/模态框与真实组字期豁免）
  useEffect(() => {
    const guardOptionSigma = (target: EventTarget | null): void => {
      sigmaGuardCleanupRef.current?.();
      const onBeforeInput = (ev: InputEvent): void => {
        const hitTarget: boolean = !target
          || ev.target === target
          || (target instanceof Node && ev.target instanceof Node && target.contains(ev.target));
        if (ev.data === '∑' && hitTarget) {
          ev.preventDefault();
          ev.stopPropagation();
          sigmaGuardCleanupRef.current?.();
        }
      };
      const timer: number = window.setTimeout(() => { sigmaGuardCleanupRef.current?.(); }, 80);
      sigmaGuardCleanupRef.current = () => {
        window.clearTimeout(timer);
        window.removeEventListener('beforeinput', onBeforeInput, true);
        sigmaGuardCleanupRef.current = null;
      };
      window.addEventListener('beforeinput', onBeforeInput, true);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.defaultPrevented) return;
      if (shouldHealStaleComposing(e, composingRef.current)) composingRef.current = false;
      if (!mightBeWorkBarShortcut(e, mac)) return;
      if (isShortcutBlockedByIme(e, composingRef.current) || isQuickSwitchOpen() || isSettingsPath(loc.pathname)) return;
      const inOverlay: boolean = isInModalOverlay(e.target, document) || isInModalOverlay(document.activeElement);
      if (inOverlay) return;
      const editing: boolean = isEditableElement(e.target) || isEditableElement(document.activeElement);
      const splitAct = matchSplitShortcut(e, editing, mac);
      const canSplitHere: boolean = isSplittableRoute(loc.pathname) && (viewportWidth <= 0 || viewportWidth >= MIN_SPLIT_VIEWPORT_W);
      if (splitAct && canSplitHere) {
        if (splitAct.type === 'mode') {
          e.preventDefault();
          const next = setSplitMode(splitAct.mode, tabs, snap, { live });
          syncSplitUrl(next, true);
          return;
        }
        if (splitAct.type === 'toggle-split-2') {
          e.preventDefault();
          const nextMode = split.mode === 'single' ? 'split-2' : 'single';
          const next = setSplitMode(nextMode, tabs, snap, { live });
          syncSplitUrl(next, true);
          return;
        }
        if (splitAct.type === 'focus-dir') {
          if (inSplitView && moveFocusByDirectionPure(split, splitAct.dir) !== split) {
            e.preventDefault();
            const next = moveFocusByDirection(splitAct.dir);
            syncSplitUrl(next, true);
          }
          return;
        }
        if (splitAct.type === 'toggle-maximize') {
          if (split.mode !== 'single' && split.panes.length > 1) {
            e.preventDefault();
            const next = toggleMaximizeSplitPane();
            syncSplitUrl(next, true);
          }
          return;
        }
        if (splitAct.type === 'close-pane') {
          if (split.mode !== 'single' && split.panes.length > 1) {
            e.preventDefault();
            const next = closeSplitPane(split.focusedPaneId);
            syncSplitUrl(next, true);
          }
          return;
        }
      }
      const targetPaneId: string | null =
        (e.target instanceof Element ? e.target.closest<HTMLElement>('[data-pane-id]')?.dataset.paneId : null)
        ?? (document.activeElement instanceof Element ? document.activeElement.closest<HTMLElement>('[data-pane-id]')?.dataset.paneId : null)
        ?? null;
      const shortcutActiveId: string = resolveShortcutActiveTabId({
        pathname: loc.pathname,
        inSplitView,
        visiblePanes,
        focusedPaneId: split.focusedPaneId,
        targetPaneId,
      });
      const act = matchTabShortcut(e, tabs, shortcutActiveId, mac, editing, inOverlay);
      if (!act) return;
      e.preventDefault();
      if (act.type === 'close' && editing) e.stopPropagation();
      cancelPendingGo();
      clearIntent();
      if (act.type === 'switch') {
        const inPane = paneBadgeMap.get(tabId(act.tab));
        if (inPane) {
          focusInScreenPane(inPane.paneId);
        } else {
          void nav(tabPath(act.tab));
        }
      } else {
        if (editing) {
          if (e.altKey) guardOptionSigma(e.target ?? document.activeElement);
          if (document.activeElement instanceof HTMLElement && isEditableElement(document.activeElement)) {
            document.activeElement.blur();
          }
        }
        closeTabSynced(act.tab);
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
    };
  }, [tabs, loc.pathname, nav, mac, snap, live, split, viewportWidth, inSplitView, visiblePanes, closeTabSynced, paneBadgeMap, focusInScreenPane, syncSplitUrl]);

  // 左右溢出微渐隐状态同步
  const syncFade = useCallback((): void => {
    const el: HTMLDivElement | null = stripRef.current;
    if (!el) return;
    const left: boolean = el.scrollLeft > 2;
    const right: boolean = el.scrollWidth - el.clientWidth - el.scrollLeft > 2;
    setFade((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
  }, []);

  // 当前激活标签自动滚动进视野（拖拽中不抢滚动）
  useEffect(() => {
    if (!activeId || drag || !stripRef.current) return;
    const el: HTMLElement | null = stripRef.current.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(activeId)}"]`);
    el?.scrollIntoView({ inline: 'nearest', block: 'nearest' });
    syncFade();
  }, [activeId, drag, syncFade]);

  // 鼠标滚轮横向滑动标签条（保留触控板原生 deltaX 手感）+ 溢出渐隐监听
  useEffect(() => {
    const el: HTMLDivElement | null = stripRef.current;
    if (!el) return undefined;
    const onWheel = (e: WheelEvent): void => {
      const maxScroll: number = el.scrollWidth - el.clientWidth;
      if (maxScroll <= 1) return;
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && e.deltaY !== 0) {
        e.preventDefault();
        const scale: number = e.deltaMode === 1 ? 24 : e.deltaMode === 2 ? el.clientWidth : 1;
        el.scrollLeft += e.deltaY * scale;
        syncFade();
      }
    };
    const onScroll = (): void => {
      syncFade();
      setMenu((m) => (m?.kind === 'tab' ? null : m));
    };
    let roRaf = 0;
    const scheduleFade = (): void => {
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        syncFade();
      });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    el.addEventListener('scroll', onScroll, { passive: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(scheduleFade);
    ro?.observe(el);
    syncFade();
    return () => {
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('scroll', onScroll);
      ro?.disconnect();
      if (roRaf) window.cancelAnimationFrame(roRaf);
    };
  }, [tabs.length, syncFade]);

  // 菜单外部点击、Esc 与窗口变化关闭
  useEffect(() => {
    if (!menu) return undefined;
    const onDown = (e: PointerEvent): void => {
      const target = e.target as Node | null;
      if (menuPopRef.current?.contains(target)) return;
      if (menu.kind === 'bar' && menuBtnRef.current?.contains(target)) return;
      setMenu(null);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setMenu(null);
    };
    const onResize = (): void => setMenu(null);
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, [menu]);

  // 路由切换或标签列表清空时收起菜单
  useEffect(() => {
    setMenu(null);
  }, [loc.pathname, tabs.length]);

  if (isSettingsPath(loc.pathname)) return null;

  const onClose = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    cancelPendingGo();
    clearIntent();
    closeTabSynced(tb);
  };

  // 双击任意工作标签（无论预览签或常驻签）直接关闭；预览签转正由正文滚动、点击与输入自动触发
  const onDoubleClickTab = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    cancelPendingGo();
    clearIntent();
    closeTabSynced(tb);
  };

  // 类浏览器指针横向拖拽换位 + 下拉出顶栏停靠到分屏边缘热区（6px 阈值防误触，绝不越过最左「看板」）。
  // 收尾交给 followPointer：松手落在 iframe 上、拖到一半切走窗口也一定收掉，不会留着监听吞下一次点击
  const onTabPointerDown = (tb: WorkTab, tabLabel: string, e: React.PointerEvent<HTMLDivElement>): void => {
    if (e.button !== 0) return;
    const target = e.target as HTMLElement | null;
    if (target?.closest('.wt-x')) return;
    const id: string = tabId(tb);

    const startX: number = e.clientX;
    const startY: number = e.clientY;
    const grabOffset: number = startX - e.currentTarget.getBoundingClientRect().left;
    let curDx: number = 0;
    let lastClientX: number = startX;
    let dragging: boolean = false;
    let dockSession: ReturnType<typeof startSplitPointerDrag> | null = null;
    let lastSwapAt: number = 0;
    let session: PointerSession | null = null;

    const onMove = (ev: PointerEvent): void => {
      const strip: HTMLDivElement | null = stripRef.current;
      if (!strip) return;
      lastClientX = ev.clientX;
      const stripRect: DOMRect = strip.getBoundingClientRect();

      if (!dragging && !dockSession) {
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < DRAG_THRESHOLD) return;
        cancelPendingGo();
        clearIntent();
        setMenu(null);
      }

      // 下拉超过标签栏底沿 14px 进入分屏边缘停靠模式
      if (ev.clientY > stripRect.bottom + 14) {
        if (!dockSession) {
          dragging = false;
          suppressClickRef.current = true;
          setDrag(null);
          // 拖进窗格时把指针抓在标签栏上：经过窗格里的 iframe（文档、应用、笔记）时停靠预览照样跟手，松手也收得到
          session?.capture(barRef.current);
          dockSession = startSplitPointerDrag({
            target: workTabToTarget(tb),
            label: tabLabel,
            startX,
            startY,
            onCommitUrl: (u: string) => { void nav(u); },
          });
        }
        dockSession.move(ev.clientX, ev.clientY);
        return;
      }

      if (dockSession) {
        dockSession.move(ev.clientX, ev.clientY);
        return;
      }

      dragging = true;
      const curEl: HTMLElement | null = strip.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(id)}"]`);
      if (!curEl) return;
      const elRect: DOMRect = curEl.getBoundingClientRect();
      // 拖到边缘自动轻推横滚
      if (ev.clientX < stripRect.left + 24 && strip.scrollLeft > 0) {
        strip.scrollLeft -= 10;
        syncFade();
      } else if (ev.clientX > stripRect.right - 24 && strip.scrollLeft < strip.scrollWidth - strip.clientWidth) {
        strip.scrollLeft += 10;
        syncFade();
      }

      // 用未变形的真实槽位 slotLeft 与恒定 grabOffset 计算位移，换位和横滚后都不跳动，且绝不越过最左「看板」
      const slotLeft: number = elRect.left - curDx;
      const desiredLeft: number = Math.max(stripRect.left, Math.min(stripRect.right - elRect.width, ev.clientX - grabOffset));
      const clampedDx: number = desiredLeft - slotLeft;
      curDx = clampedDx;
      const dragCenter: number = desiredLeft + elRect.width / 2;

      const now: number = Date.now();
      if (now - lastSwapAt >= 45) {
        const nodes: HTMLElement[] = [...strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')];
        const curIdx: number = nodes.findIndex((n: HTMLElement) => n.dataset.tabId === id);
        if (curIdx >= 0) {
          let targetIdx: number = curIdx;
          if (curIdx > 0) {
            const leftRect: DOMRect = nodes[curIdx - 1].getBoundingClientRect();
            if (dragCenter < leftRect.left + leftRect.width * 0.5) targetIdx = curIdx - 1;
          }
          if (targetIdx === curIdx && curIdx < nodes.length - 1) {
            const rightRect: DOMRect = nodes[curIdx + 1].getBoundingClientRect();
            if (dragCenter > rightRect.left + rightRect.width * 0.5) targetIdx = curIdx + 1;
          }
          if (targetIdx !== curIdx) {
            suppressClickRef.current = true;
            reorderWorkTabs(id, targetIdx);
            lastSwapAt = now;
            window.requestAnimationFrame(() => {
              const s: HTMLDivElement | null = stripRef.current;
              const movedEl: HTMLElement | null = s?.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(id)}"]`) ?? null;
              if (s && movedEl) {
                const sRect: DOMRect = s.getBoundingClientRect();
                const mRect: DOMRect = movedEl.getBoundingClientRect();
                const nextSlot: number = mRect.left - curDx;
                const nextDesired: number = Math.max(sRect.left, Math.min(sRect.right - mRect.width, lastClientX - grabOffset));
                curDx = nextDesired - nextSlot;
                setDrag((d) => (d && d.id === id ? { id, dx: curDx } : d));
              }
            });
          }
        }
      }
      setDrag({ id, dx: clampedDx });
    };

    const finish = (reason: PointerEndReason): void => {
      // 同一时刻只有一次拖拽活着：新的按下先由 followPointer 把旧的按取消收掉，才轮到这里开新的
      dragCancelRef.current = null;
      if (dockSession) {
        dockSession.finish(reason !== 'up');
        dockSession = null;
      }
      if (dragging) setDrag(null);
      if (!suppressClickRef.current) return;
      // 正常松手：拦下紧跟着的那一下 click 再放开；取消（松手没收到、切走窗口、又按了一次）没有尾随的 click，马上放开
      if (reason === 'up') {
        window.setTimeout(() => {
          suppressClickRef.current = false;
        }, 0);
      } else {
        suppressClickRef.current = false;
      }
    };

    session = followPointer(e.nativeEvent, { move: onMove, end: finish });
    dragCancelRef.current = (): void => {
      session?.stop();
      finish('cancel');
    };
  };

  const onTabLinkClick = (e: React.MouseEvent): void => {
    if (suppressClickRef.current) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const paneId: string | null = e.currentTarget.getAttribute('data-target-pane');
    if (paneId && !e.defaultPrevented && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && e.button === 0) {
      e.preventDefault();
      e.stopPropagation();
      focusInScreenPane(paneId);
    }
  };

  const onTabContextMenu = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    setMenu({
      kind: 'tab',
      tab: tb,
      trigger: { left: e.clientX, right: e.clientX, top: e.clientY, bottom: e.clientY },
    });
  };

  const onBarMenuClick = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.preventDefault();
    e.stopPropagation();
    if (menu?.kind === 'bar') {
      setMenu(null);
      return;
    }
    const r: DOMRect = e.currentTarget.getBoundingClientRect();
    setMenu({ kind: 'bar', trigger: { left: r.left, right: r.right, top: r.top, bottom: r.bottom } });
  };

  const boardPaneBadge = paneBadgeMap.get('board');
  const boardIp = intentProps('/');
  const onBoard: boolean = loc.pathname === '/';
  const keepClick = (e: React.MouseEvent): void => {
    if (e.button === 0) e.preventDefault();
  };

  // 计算 Portal 菜单定位与可用状态
  const menuBox: AnchorPopBox | null = menu && typeof window !== 'undefined'
    ? anchorPop({
        trigger: menu.trigger,
        width: 164,
        height: menu.kind === 'tab' ? 156 : 124,
        viewport: { width: window.innerWidth, height: window.innerHeight },
        align: menu.kind === 'bar' ? 'right' : 'left',
        prefer: 'below',
        gap: 4,
      })
    : null;

  const menuTarget: WorkTab | null = menu?.kind === 'tab' ? menu.tab : active;
  const menuTargetIdx: number = menuTarget ? tabs.findIndex((t: WorkTab) => tabId(t) === tabId(menuTarget)) : -1;
  const canCloseOther: boolean = !!menuTarget && tabs.length > 1;
  const canCloseRight: boolean = menuTargetIdx >= 0 && menuTargetIdx < tabs.length - 1;
  const canCloseAll: boolean = tabs.length > 0;

  return (
    <div
      ref={barRef}
      className={`wt-bar${drag ? ' is-dragging' : ''}${altHeld ? ' alt-held' : ''}`}
      role="navigation"
      aria-label="工作标签页"
      data-testid="work-tabbar"
      onDragStart={(e: React.DragEvent) => e.preventDefault()}
    >
      <Link
        to="/"
        className={`wt-home${onBoard ? ' on' : ''}${boardPaneBadge ? ' in-pane' : ''}${boardPaneBadge?.focused ? ' in-pane-focus' : ''}`}
        data-target-pane={boardPaneBadge?.paneId}
        title="返回看板"
        draggable={false}
        onMouseDown={keepClick}
        onContextMenu={(e: React.MouseEvent) => e.preventDefault()}
        {...boardIp}
        onClick={(e: React.MouseEvent<HTMLAnchorElement>) => {
          onTabLinkClick(e);
          boardIp.onClick(e);
        }}
      >
        <LayoutDashboard aria-hidden="true" />
        <span>看板</span>
        {boardPaneBadge ? <span className="wt-pidx" data-testid="wt-pane-badge-board">{boardPaneBadge.index}</span> : null}
      </Link>
      <div className={`wt-strip-wrap${fade.left ? ' fade-l' : ''}${fade.right ? ' fade-r' : ''}`}>
        <div className="wt-strip" ref={stripRef} role="tablist" aria-label="已打开的话题与专项">
          {tabs.map((tb: WorkTab, idx: number) => {
            const id: string = tabId(tb);
            const to: string = tabPath(tb);
            const isOn: boolean = id === activeId;
            const paneBadge = paneBadgeMap.get(id);
            const isPreview: boolean = Boolean(tb.preview);
            const isDragging: boolean = drag?.id === id;
            const shortcut: string = tabShortcutHint(idx, tabs.length, mac);
            const previewNote: string = isPreview ? ' · 预览签 · 双击关闭' : ' · 双击关闭';
            const badge: string = altHeld ? tabShortcutBadge(idx, tabs.length) : '';
            const dragStyle: React.CSSProperties | undefined = isDragging
              ? { transform: `translate3d(${Math.round(drag?.dx ?? 0)}px, 0, 0)` }
              : undefined;

            if (tb.type === 'activity') {
              const unreadAct: number = snap?.room_unread?.activity ?? 0;
              const ip = intentProps(to);
              return (
                <div
                  key={id}
                  data-tab-id={id}
                  data-preview={isPreview ? '1' : undefined}
                  role="tab"
                  aria-selected={isOn}
                  style={dragStyle}
                  className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                  onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, '全部动态', e)}
                  onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                  onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
                >
                  <Link
                    to={to}
                    className="wt-link"
                    data-target-pane={paneBadge?.paneId}
                    title={`全部动态${shortcut}${previewNote}`}
                    draggable={false}
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                    {...ip}
                    onClick={(e: React.MouseEvent) => {
                      onTabLinkClick(e);
                      ip.onClick(e);
                    }}
                  >
                    <span className="wt-lead">
                      <Activity aria-hidden="true" />
                    </span>
                    {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                    <span className="wt-lbl">全部动态</span>
                    {unreadAct > 0 ? <span className="wt-act-num short" aria-label={`${unreadAct} 条未读`}>{unreadAct > 99 ? '99+' : unreadAct}</span> : null}
                    {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                  </Link>
                  <button
                    type="button"
                    className="wt-x"
                    aria-label="关闭标签 全部动态"
                    title="关闭标签"
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                    onClick={(e: React.MouseEvent) => onClose(tb, e)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              );
            }

            if (tb.type === 'butler') {
              const bt: SnapshotTopic | undefined = snap?.butler_key ? topicMap.get(snap.butler_key) : undefined;
              const btView = bt ? selectTopicView(bt, { qKeys, live }) : null;
              const btTone: ToneKey | null = btView ? btView.tone : null;
              const showDot: boolean = !!btView && (btView.waiting || btView.stopped || btView.stuck || btView.doing || btView.unreadResult);
              const ip = intentProps(to);
              return (
                <div
                  key={id}
                  data-tab-id={id}
                  data-preview={isPreview ? '1' : undefined}
                  role="tab"
                  aria-selected={isOn}
                  style={dragStyle}
                  className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                  onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, '管家', e)}
                  onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                  onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
                >
                  <Link
                    to={to}
                    className="wt-link"
                    data-target-pane={paneBadge?.paneId}
                    title={`管家对话${shortcut}${previewNote}`}
                    draggable={false}
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                    {...ip}
                    onClick={(e: React.MouseEvent) => {
                      onTabLinkClick(e);
                      ip.onClick(e);
                    }}
                  >
                    <span className="wt-lead">
                      {showDot && btTone ? <Dot tone={btTone} /> : <RoleAvatar name="butler" size={14} />}
                    </span>
                    {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                    <span className="wt-lbl">管家</span>
                    {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                  </Link>
                  <button
                    type="button"
                    className="wt-x"
                    aria-label="关闭标签 管家"
                    title="关闭标签"
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                    onClick={(e: React.MouseEvent) => onClose(tb, e)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              );
            }

            if (tb.type === 'project') {
              const p: SnapshotProject | undefined = projectMap.get(tb.key);
              const title: string = p?.title ?? tb.key;
              const lead: SnapshotTopic | undefined = p?.lead_topic_key ? topicMap.get(p.lead_topic_key) : undefined;
              const leadView = lead ? selectTopicView(lead, { qKeys, live }) : null;
              const leadTone: ToneKey | null = leadView ? leadView.tone : null;
              const showDot: boolean = !!leadView && (leadView.waiting || leadView.stopped || leadView.stuck || leadView.doing || leadView.unreadResult);
              const ip = intentProps(to);
              return (
                <div
                  key={id}
                  data-tab-id={id}
                  data-preview={isPreview ? '1' : undefined}
                  role="tab"
                  aria-selected={isOn}
                  style={dragStyle}
                  className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                  onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, title, e)}
                  onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                  onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
                >
                  <Link
                    to={to}
                    className="wt-link"
                    data-target-pane={paneBadge?.paneId}
                    title={`与「${title}」负责人对话${shortcut}${previewNote}`}
                    draggable={false}
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                    {...ip}
                    onClick={(e: React.MouseEvent) => {
                      onTabLinkClick(e);
                      ip.onClick(e);
                    }}
                  >
                    <span className="wt-lead">
                      {showDot && leadTone ? <Dot tone={leadTone} /> : <Folder className="wt-ic" aria-hidden="true" />}
                    </span>
                    {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                    <span className="wt-lbl">{title}</span>
                    {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                  </Link>
                  <button
                    type="button"
                    className="wt-x"
                    aria-label={`关闭标签 ${title}`}
                    title="关闭标签"
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                    onClick={(e: React.MouseEvent) => onClose(tb, e)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              );
            }
            if (tb.type === 'app') {
              const app: WorkbenchAppItem | undefined = appMap.get(tb.key);
              const title: string = app?.shortTitle || app?.title || tb.key;
              const fullTitle: string = app?.title || tb.key;
              const ip = intentProps(to);
              return (
                <div
                  key={id}
                  data-tab-id={id}
                  data-preview={isPreview ? '1' : undefined}
                  role="tab"
                  aria-selected={isOn}
                  style={dragStyle}
                  className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                  onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, fullTitle, e)}
                  onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                  onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
                >
                  <Link
                    to={to}
                    className="wt-link"
                    data-target-pane={paneBadge?.paneId}
                    title={`${fullTitle}${shortcut}${previewNote}`}
                    draggable={false}
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                    {...ip}
                    onClick={(e: React.MouseEvent) => {
                      onTabLinkClick(e);
                      ip.onClick(e);
                    }}
                  >
                    <span className="wt-lead">
                      <WorkbenchIcon name={app?.icon ?? 'grid'} className="wt-ic" />
                    </span>
                    {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                    <span className="wt-lbl">{title}</span>
                    {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                  </Link>
                  <button
                    type="button"
                    className="wt-x"
                    aria-label={`关闭标签 ${fullTitle}`}
                    title="关闭标签"
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                    onClick={(e: React.MouseEvent) => onClose(tb, e)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              );
            }
            if (tb.type === 'doc') {
              const parsedDoc = parseDocKey(tb.key);
              const artifactMeta = parsedDoc?.docKind === 'artifact' ? getArtifactMeta(tb.key) : undefined;
              const canvasMeta = parsedDoc?.docKind === 'canvas' ? getCanvasMeta(tb.key) : undefined;
              const liveTitle: string | undefined = parsedDoc?.docKind === 'note'
                ? noteEntries[`${parsedDoc.scope}:${parsedDoc.targetKey}`]?.meta?.feishu?.doc_title
                : parsedDoc?.docKind === 'canvas'
                  ? (canvasMeta?.caption || tb.title)
                  : (artifactMeta?.name || tb.title);
              const metaDoc = resolveDocDisplayMeta(tb.key, snap, { docTitleOverride: liveTitle, docUrlOverride: artifactMeta?.link });
              const title: string = metaDoc.shortTitle || metaDoc.title || tb.key;
              const fullTitle: string = metaDoc.title || tb.key;
              const ip = intentProps(to);
              return (
                <div
                  key={id}
                  data-tab-id={id}
                  data-preview={isPreview ? '1' : undefined}
                  role="tab"
                  aria-selected={isOn}
                  style={dragStyle}
                  className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                  onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, fullTitle, e)}
                  onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                  onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
                >
                  <Link
                    to={to}
                    className="wt-link"
                    data-target-pane={paneBadge?.paneId}
                    title={`${fullTitle}${shortcut}${previewNote}`}
                    draggable={false}
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                    {...ip}
                    onClick={(e: React.MouseEvent) => {
                      onTabLinkClick(e);
                      ip.onClick(e);
                    }}
                  >
                    <span className="wt-lead">
                      {parsedDoc?.docKind === 'artifact' ? (
                        <ArtifactFileIcon name={title} ext={artifactMeta?.ext} className="wt-ic" />
                      ) : parsedDoc?.docKind === 'canvas' ? (
                        <LayoutTemplate className="wt-ic" aria-hidden="true" />
                      ) : (
                        <FileText className="wt-ic" aria-hidden="true" />
                      )}
                    </span>
                    {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                    <span className="wt-lbl">{title}</span>
                    {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                  </Link>
                  <button
                    type="button"
                    className="wt-x"
                    aria-label={`关闭标签 ${fullTitle}`}
                    title="关闭标签"
                    onMouseDown={keepClick}
                    onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                    onClick={(e: React.MouseEvent) => onClose(tb, e)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              );
            }
            const t: SnapshotTopic | undefined = topicMap.get(tb.key);
            const tView = t ? selectTopicView(t, { qKeys, live }) : null;
            const tone: ToneKey = tView ? tView.tone : 'idle';
            const code: string = t?.number ? `T${t.number}` : '';
            const group: string = t?.chat ? groupTag(t) : '';
            const label: string = t ? (group ? `${group} · ${t.title}` : t.title) : tb.key;
            const ip = intentProps(to);
            return (
              <div
                key={id}
                data-tab-id={id}
                data-preview={isPreview ? '1' : undefined}
                role="tab"
                aria-selected={isOn}
                style={dragStyle}
                className={`wt-tab${isOn ? ' on' : ''}${paneBadge ? ' in-pane' : ''}${paneBadge?.focused ? ' in-pane-focus' : ''}${isPreview ? ' is-preview' : ''}${tView?.unreadResult ? ' unseen' : ''}${isDragging ? ' dragging' : ''}${badge ? ' has-hint' : ''}`}
                onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, code ? `${code} ${label}` : label, e)}
                onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onClose(tb, e); }}
              >
                <Link
                  to={to}
                  className="wt-link"
                  data-target-pane={paneBadge?.paneId}
                  title={`${code ? `${code} ` : ''}${label}${shortcut}${previewNote}`}
                  draggable={false}
                  onMouseDown={keepClick}
                  onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                  {...ip}
                  onClick={(e: React.MouseEvent) => {
                    onTabLinkClick(e);
                    ip.onClick(e);
                  }}
                >
                  <span className="wt-lead"><Dot tone={tone} /></span>
                  {badge ? <kbd className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</kbd> : null}
                  {t?.number ? <TopicBadge number={t.number} className="wt-code" /> : null}
                  <span className="wt-lbl">{label}</span>
                  {paneBadge ? <span className="wt-pidx" data-testid={`wt-pane-badge-${id}`}>{paneBadge.index}</span> : null}
                </Link>
                <button
                  type="button"
                  className="wt-x"
                  aria-label={`关闭标签 ${code || label}`}
                  title="关闭标签"
                  onMouseDown={keepClick}
                  onDoubleClick={(e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); }}
                  onClick={(e: React.MouseEvent) => onClose(tb, e)}
                >
                  <X aria-hidden="true" />
                </button>
              </div>
            );
          })}
        </div>
      </div>
      {showSyncHint ? (
        <span className="wt-sync" role="status" aria-live="polite" data-testid="work-tab-syncing">
          <Dot tone="running" />
          <span>正在同步</span>
        </span>
      ) : null}
      {tabs.length > 0 ? (
        <button
          ref={menuBtnRef}
          type="button"
          className={`wt-more${menu?.kind === 'bar' ? ' on' : ''}`}
          aria-label="标签页操作"
          title="标签页操作"
          aria-haspopup="menu"
          aria-expanded={menu?.kind === 'bar'}
          data-testid="work-tab-menu-btn"
          onMouseDown={keepClick}
          onClick={onBarMenuClick}
        >
          <MoreHorizontal aria-hidden="true" />
        </button>
      ) : null}
      <SplitSwitcher
        state={split}
        viewportWidth={viewportWidth}
        stageWidth={stageWidth}
        tabs={tabs}
        snap={snap}
        live={live}
        onSyncUrl={(url: string) => {
          if (url !== `${loc.pathname}${loc.search}`) void nav(url, { replace: true });
        }}
      />
      {menu && menuBox
        ? createPortal(
            <div
              ref={menuPopRef}
              className="wt-menu"
              role="menu"
              aria-label="标签页操作"
              data-testid="work-tab-menu"
              style={{
                position: 'fixed',
                left: menuBox.left,
                width: menuBox.width,
                ...(menuBox.top !== undefined ? { top: menuBox.top } : { bottom: menuBox.bottom }),
                zIndex: 80,
              }}
            >
              {menu.kind === 'tab' ? (
                <button
                  type="button"
                  role="menuitem"
                  className="wt-mi"
                  data-testid="wt-mi-close"
                  onClick={() => {
                    setMenu(null);
                    closeTabSynced(menu.tab);
                  }}
                >
                  关闭标签
                </button>
              ) : null}
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="wt-mi-other"
                disabled={!canCloseOther}
                onClick={() => {
                  const keepId: string | null = menuTarget ? tabId(menuTarget) : null;
                  const closingIds = new Set<string>(
                    tabs.filter((t: WorkTab) => tabId(t) !== keepId).map((t: WorkTab) => tabId(t)),
                  );
                  setMenu(null);
                  closeBatchTabsSynced(closingIds, () => closeOtherWorkTabs(loc.pathname, menuTarget));
                }}
              >
                关闭其他标签
              </button>
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="wt-mi-right"
                disabled={!canCloseRight}
                onClick={() => {
                  if (!menuTarget) return;
                  const idx: number = tabs.findIndex((t: WorkTab) => tabId(t) === tabId(menuTarget));
                  const closingIds = new Set<string>(
                    idx >= 0 ? tabs.slice(idx + 1).map((t: WorkTab) => tabId(t)) : [],
                  );
                  setMenu(null);
                  closeBatchTabsSynced(closingIds, () => closeRightWorkTabs(menuTarget, loc.pathname));
                }}
              >
                关闭右侧标签
              </button>
              <div className="wt-msep" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="wt-mi danger"
                data-testid="wt-mi-all"
                disabled={!canCloseAll}
                onClick={() => {
                  const closingIds = new Set<string>(tabs.map((t: WorkTab) => tabId(t)));
                  setMenu(null);
                  closeBatchTabsSynced(closingIds, () => closeAllWorkTabs(loc.pathname));
                }}
              >
                关闭全部标签
              </button>
            </div>,
            portalRoot(),
          )
        : null}
    </div>
  );
};
