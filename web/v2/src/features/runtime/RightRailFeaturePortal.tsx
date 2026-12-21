/**
 * 全局右侧单槽业务内容桥接器（RightRailFeaturePortal）：
 * - 不改动 shell/RightRailHost.tsx，通过受管 Portal 节点挂载 topic_ctx / runtime / branch；
 * - 增强槽互切时同步隐藏原生 SlotBody 新挂载子节点并附直接子节点轻量 MutationObserver，杜绝占位泄漏；
 * - 兼容 StrictMode 对称挂载/卸载，桌面切换并排/浮层复用同一 Portal 节点保留草稿且不劫持焦点；
 * - 手机关闭 Sheet 绝不重建 Portal 或泄漏定时器与全树监听，退场等待上限留足 480ms 余量。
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
  const wasOpenDesktopRef = React.useRef(false);

  const isOpenEnhanced = isEnhancedSlot(rail.slot);
  const effectiveSplitRef = React.useRef(false);
  effectiveSplitRef.current = Boolean(isOpenEnhanced && !isMobile && rail.splitMode && isWide);

  const detachPortal = React.useCallback((): void => {
    for (const item of hiddenSiblingsRef.current) {
      if (item.el.isConnected) {
        item.el.style.display = item.prevDisplay;
      }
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

  // 声明在主挂载 useLayoutEffect 之前：StrictMode 双挂载时先执行本清理再由下方挂载副作用对称重挂，杜绝初始白屏
  React.useLayoutEffect(() => {
    return () => {
      detachPortal();
    };
  }, [detachPortal]);

  // 同步当前或退场中的增强快照：
  // 1) 切到非增强槽位（notes/panel 等）不论桌面还是手机立即清零，杜绝串台；
  // 2) 手机关闭 Sheet（rail.slot === null）绝不重建 Portal，仅在脱离 DOM 或 480ms 上限内清理（留足 280ms 退场余量）。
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
    const hardTimer = window.setTimeout(finishExit, 480);
    rafId = window.requestAnimationFrame(checkDisconnected);
    return () => {
      done = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      window.clearTimeout(hardTimer);
    };
  }, [detachPortal, isMobile, isOpenEnhanced, rail.meta, rail.slot, rail.splitMode, rail.targetId]);

  // 挂载/同步受管 Portal：
  // - 切回非增强槽位（notes/panel）时在 useLayoutEffect 同步拆离 Portal，消除 paint 前一帧闪影；
  // - 将 rail.slot / rail.targetId 纳入依赖，增强槽互切时立刻清理失联引用并隐藏原生 SlotBody 新节点；
  // - 挂仅监听 host 直接子节点的轻量 MutationObserver({ childList: true, subtree: false })；
  // - 严禁将 rail.splitMode 纳入依赖，桌面切换并排/浮层模式时复用同一 Portal 节点保留草稿。
  React.useLayoutEffect(() => {
    if (typeof document === 'undefined') return undefined;
    if (!isOpenEnhanced) {
      if (rail.slot !== null || !isMobile || prefersReducedMotion()) {
        detachPortal();
      }
      return undefined;
    }

    let bodyObserver: MutationObserver | null = null;
    let hostChildObserver: MutationObserver | null = null;
    let safetyTimer: number | null = null;

    const syncHiddenSiblings = (host: HTMLElement, portalNode: HTMLElement): void => {
      // 清理已被 React 卸载的失联引用，避免增强槽互切反复堆积
      hiddenSiblingsRef.current = hiddenSiblingsRef.current.filter((item) => item.el.isConnected);
      const tracked = new Set(hiddenSiblingsRef.current.map((item) => item.el));
      for (const child of Array.from(host.children)) {
        if (child === portalNode || !(child instanceof HTMLElement)) continue;
        if (child.style.display === 'none') continue;
        if (!tracked.has(child)) {
          hiddenSiblingsRef.current.push({ el: child, prevDisplay: child.style.display });
          tracked.add(child);
        }
        child.style.display = 'none';
      }
    };

    const watchHostDirectChildren = (host: HTMLElement, portalNode: HTMLElement): void => {
      if (typeof MutationObserver === 'undefined') return;
      hostChildObserver?.disconnect();
      hostChildObserver = new MutationObserver(() => {
        if (mountedHostRef.current === host && nodeRef.current === portalNode) {
          syncHiddenSiblings(host, portalNode);
        }
      });
      hostChildObserver.observe(host, { childList: true, subtree: false });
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
        watchHostDirectChildren(host, nodeRef.current);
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
      watchHostDirectChildren(host, node);
      setPortalEl(node);
      return true;
    };

    if (!attach() && typeof MutationObserver !== 'undefined') {
      bodyObserver = new MutationObserver(() => {
        if (attach() && bodyObserver) {
          bodyObserver.disconnect();
          bodyObserver = null;
          if (safetyTimer !== null) {
            window.clearTimeout(safetyTimer);
            safetyTimer = null;
          }
        }
      });
      bodyObserver.observe(document.body, { childList: true, subtree: true });
      safetyTimer = window.setTimeout(() => {
        bodyObserver?.disconnect();
        bodyObserver = null;
        safetyTimer = null;
      }, 1500);
    }

    return () => {
      bodyObserver?.disconnect();
      bodyObserver = null;
      hostChildObserver?.disconnect();
      hostChildObserver = null;
      if (safetyTimer !== null) {
        window.clearTimeout(safetyTimer);
        safetyTimer = null;
      }
    };
  }, [detachPortal, isMobile, isOpenEnhanced, rail.slot, rail.targetId]);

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

  // 桌面焦点管理：仅在右侧栏从关闭态首次打开时记录焦点并在真实关闭时还原；
  // 切换并排/浮层模式绝不劫持当前输入框焦点，也不把顶栏切换按钮误记为来源焦点。
  React.useEffect(() => {
    if (isMobile) {
      wasOpenDesktopRef.current = false;
      prevFocusRef.current = null;
      return undefined;
    }

    if (isOpenEnhanced && portalEl) {
      if (!wasOpenDesktopRef.current) {
        wasOpenDesktopRef.current = true;
        const activeEl = document.activeElement;
        if (activeEl instanceof HTMLElement && !activeEl.closest('section[data-rail-slot]')) {
          prevFocusRef.current = activeEl;
        }
        if (!effectiveSplitRef.current) {
          const raf = window.requestAnimationFrame(() => {
            if (!portalEl.isConnected) return;
            const cur = document.activeElement;
            if (cur instanceof HTMLElement && cur.closest('section[data-rail-slot]')) return;
            const focusable = portalEl.querySelector<HTMLElement>(
              'button:not([disabled]), [href], input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
            );
            (focusable ?? portalEl).focus({ preventScroll: true });
          });
          return () => window.cancelAnimationFrame(raf);
        }
      }
      return undefined;
    }

    if (!isOpenEnhanced && wasOpenDesktopRef.current) {
      wasOpenDesktopRef.current = false;
      const prev = prevFocusRef.current;
      prevFocusRef.current = null;
      if (prev && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
    }
    return undefined;
  }, [isMobile, isOpenEnhanced, portalEl]);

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
