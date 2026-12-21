/**
 * 全局右侧单槽业务内容桥接器（RightRailFeaturePortal）：
 * - 不改动 shell/RightRailHost.tsx，通过受管 Portal 节点挂载 topic_ctx / runtime / branch；
 * - 切到非增强槽位立刻清 lastEnhanced 杜绝串台，关闭手机 Sheet 绝不重建 Portal 或泄漏定时器与 MutationObserver；
 * - 桌面切换并排/浮层模式复用同一 Portal 节点保草稿，TopicContextDrawer / BranchSplitPane 均按 targetId 设 key。
 */
import * as React from 'react';
import { createPortal } from 'react-dom';
import { useRightRail } from '@v2/store';
import { BranchSplitPane } from '@v2/features/branch';
import { SessionRuntimeDrawer } from './SessionRuntimeDrawer';
import { TopicContextDrawer } from './TopicContextDrawer';

type EnhancedSlot = 'topic_ctx' | 'runtime' | 'branch';

interface EnhancedRailSnapshot {
  slot: EnhancedSlot;
  targetId: string;
  splitMode: boolean;
  meta?: Record<string, unknown>;
}

function isEnhancedSlot(slot: string | null): slot is EnhancedSlot {
  return slot === 'topic_ctx' || slot === 'runtime' || slot === 'branch';
}

function findRightRailBodyContainer(isMobile: boolean): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  if (!isMobile) {
    const section = document.querySelector<HTMLElement>('section[data-rail-slot]');
    if (!section) return null;
    // RightRailHost 桌面结构：子元素 0 为顶栏，子元素 1 为滚动正文容器
    const body = section.children.item(1);
    return body instanceof HTMLElement ? body : null;
  }
  const sheet = document.querySelector<HTMLElement>('[data-slot="drawer"][data-side="bottom"]');
  if (!sheet) return null;
  const last = sheet.lastElementChild;
  return last instanceof HTMLElement ? last : null;
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function useViewportFlags(): { isMobile: boolean; isWide: boolean } {
  const read = (): { isMobile: boolean; isWide: boolean } => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return { isMobile: false, isWide: true };
    }
    return {
      isMobile: !window.matchMedia('(min-width: 768px)').matches,
      isWide: window.matchMedia('(min-width: 1024px)').matches,
    };
  };
  const [vp, setVp] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mqMob = window.matchMedia('(min-width: 768px)');
    const mqWide = window.matchMedia('(min-width: 1024px)');
    const sync = (): void => setVp({ isMobile: !mqMob.matches, isWide: mqWide.matches });
    mqMob.addEventListener('change', sync);
    mqWide.addEventListener('change', sync);
    return () => {
      mqMob.removeEventListener('change', sync);
      mqWide.removeEventListener('change', sync);
    };
  }, []);
  return vp;
}

export function RightRailFeaturePortal(): React.ReactElement | null {
  const rail = useRightRail();
  const { isMobile, isWide } = useViewportFlags();
  const [portalEl, setPortalEl] = React.useState<HTMLDivElement | null>(null);
  const [lastEnhanced, setLastEnhanced] = React.useState<EnhancedRailSnapshot | null>(null);

  const mountedHostRef = React.useRef<HTMLElement | null>(null);
  const nodeRef = React.useRef<HTMLDivElement | null>(null);
  const hiddenSiblingsRef = React.useRef<Array<{ el: HTMLElement; prevDisplay: string }>>([]);
  const prevFocusRef = React.useRef<HTMLElement | null>(null);

  const isOpenEnhanced = isEnhancedSlot(rail.slot);

  const detachPortal = React.useCallback((): void => {
    for (const item of hiddenSiblingsRef.current) {
      item.el.style.display = item.prevDisplay;
    }
    hiddenSiblingsRef.current = [];

    const host = mountedHostRef.current;
    const node = nodeRef.current;
    if (host) {
      host.removeAttribute('data-v2-rail-enhanced');
      if (node && node.parentNode === host) {
        host.removeChild(node);
      }
    }
    mountedHostRef.current = null;
    nodeRef.current = null;
    setPortalEl(null);
  }, []);

  // 同步当前或退场中的增强快照：
  // 1) 切到非增强槽位（notes/panel 等）不论桌面还是手机立即清零，杜绝串台；
  // 2) 手机关闭 Sheet（rail.slot === null）时绝不重建 Portal，仅在 Sheet 退场完毕或 320ms 上限内清理并置空。
  React.useEffect(() => {
    if (isEnhancedSlot(rail.slot)) {
      setLastEnhanced({
        slot: rail.slot,
        targetId: rail.targetId,
        splitMode: rail.splitMode,
        meta: rail.meta,
      });
      return undefined;
    }

    if (rail.slot !== null || !isMobile || prefersReducedMotion()) {
      setLastEnhanced(null);
      detachPortal();
      return undefined;
    }

    const host = mountedHostRef.current;
    if (!host || !host.isConnected) {
      setLastEnhanced(null);
      detachPortal();
      return undefined;
    }

    let done = false;
    let rafId = 0;
    const finishExit = (): void => {
      if (done) return;
      done = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      window.clearTimeout(hardTimer);
      setLastEnhanced(null);
      detachPortal();
    };
    const checkDisconnected = (): void => {
      if (done) return;
      if (!host.isConnected) {
        finishExit();
        return;
      }
      rafId = window.requestAnimationFrame(checkDisconnected);
    };
    const hardTimer = window.setTimeout(finishExit, 320);
    rafId = window.requestAnimationFrame(checkDisconnected);
    return () => {
      done = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      window.clearTimeout(hardTimer);
    };
  }, [detachPortal, isMobile, isOpenEnhanced, rail.meta, rail.slot, rail.splitMode, rail.targetId]);

  // 仅在真正处于打开态的增强槽位（isOpenEnhanced === true）或视口跨 768px 时挂载/迁移 Portal；
  // 绝不将 rail.splitMode 纳入依赖，桌面切换并排/浮层模式时复用同一 Portal 节点保留草稿。
  React.useLayoutEffect(() => {
    if (!isOpenEnhanced || typeof document === 'undefined') {
      return undefined;
    }

    let observer: MutationObserver | null = null;
    let safetyTimer: number | null = null;

    const syncHiddenSiblings = (host: HTMLElement, portalNode: HTMLElement): void => {
      for (const child of Array.from(host.children)) {
        if (child === portalNode || !(child instanceof HTMLElement)) continue;
        if (child.style.display === 'none') continue;
        hiddenSiblingsRef.current.push({ el: child, prevDisplay: child.style.display });
        child.style.display = 'none';
      }
    };

    const attach = (): boolean => {
      const host = findRightRailBodyContainer(isMobile);
      if (!host || !host.isConnected) return false;
      if (
        mountedHostRef.current === host &&
        nodeRef.current &&
        nodeRef.current.parentNode === host
      ) {
        syncHiddenSiblings(host, nodeRef.current);
        return true;
      }

      detachPortal();
      const node = document.createElement('div');
      node.dataset.v2RailPortal = 'true';
      node.className = 'h-full outline-none';
      node.tabIndex = -1;
      mountedHostRef.current = host;
      nodeRef.current = node;
      syncHiddenSiblings(host, node);
      host.setAttribute('data-v2-rail-enhanced', 'true');
      host.appendChild(node);
      setPortalEl(node);
      return true;
    };

    if (!attach() && typeof MutationObserver !== 'undefined') {
      observer = new MutationObserver(() => {
        if (attach() && observer) {
          observer.disconnect();
          observer = null;
          if (safetyTimer !== null) {
            window.clearTimeout(safetyTimer);
            safetyTimer = null;
          }
        }
      });
      observer.observe(document.body, { childList: true, subtree: true });
      safetyTimer = window.setTimeout(() => {
        observer?.disconnect();
        observer = null;
        safetyTimer = null;
      }, 1500);
    }

    return () => {
      observer?.disconnect();
      observer = null;
      if (safetyTimer !== null) {
        window.clearTimeout(safetyTimer);
        safetyTimer = null;
      }
    };
  }, [detachPortal, isMobile, isOpenEnhanced]);

  React.useEffect(() => {
    return () => {
      detachPortal();
    };
  }, [detachPortal]);

  const active: EnhancedRailSnapshot | null = isEnhancedSlot(rail.slot)
    ? {
        slot: rail.slot,
        targetId: rail.targetId,
        splitMode: rail.splitMode,
        meta: rail.meta,
      }
    : isMobile
      ? lastEnhanced
      : null;

  // 切话题或槽位时将右侧容器滚回顶部
  React.useEffect(() => {
    if (mountedHostRef.current && active) {
      mountedHostRef.current.scrollTop = 0;
    }
  }, [active?.slot, active?.targetId]);

  const effectiveSplit = Boolean(active && !isMobile && active.splitMode && isWide);

  // 桌面浮层抽屉打开时管理初始焦点，关闭时还原焦点
  React.useEffect(() => {
    if (!isOpenEnhanced || isMobile || effectiveSplit || !portalEl) return undefined;
    prevFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const raf = window.requestAnimationFrame(() => {
      if (!portalEl.isConnected) return;
      const focusable = portalEl.querySelector<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
      );
      (focusable ?? portalEl).focus({ preventScroll: true });
    });
    return () => {
      window.cancelAnimationFrame(raf);
      const prev = prevFocusRef.current;
      prevFocusRef.current = null;
      if (prev && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
    };
  }, [effectiveSplit, isMobile, isOpenEnhanced, portalEl]);

  if (!active || !portalEl || !portalEl.isConnected) return null;

  const content =
    active.slot === 'runtime' ? (
      <SessionRuntimeDrawer targetId={active.targetId} />
    ) : active.slot === 'branch' ? (
      <BranchSplitPane key={active.targetId} originTopicId={active.targetId} />
    ) : (
      <TopicContextDrawer
        key={active.targetId}
        topicId={active.targetId}
        closeOverlayOnNavigate={!effectiveSplit}
        railMeta={active.meta}
      />
    );

  return createPortal(content, portalEl);
}
