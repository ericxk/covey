/**
 * 全局右侧单槽业务内容桥接器（RightRailFeaturePortal）：
 * 不改动 shell/RightRailHost.tsx，通过受管 Portal 节点把 topic_ctx / runtime / branch 三个核心槽位
 * 挂载进 RightRailHost 的滚动容器（同时兼容桌面抽屉、宽屏并排对照与手机贴底 Sheet）。
 */
import * as React from 'react';
import { createPortal } from 'react-dom';
import { useRightRail } from '@v2/store';
import { BranchSplitPane } from '@v2/features/branch';
import { SessionRuntimeDrawer } from './SessionRuntimeDrawer';
import { TopicContextDrawer } from './TopicContextDrawer';

type EnhancedSlot = 'topic_ctx' | 'runtime' | 'branch';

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
  const [lastEnhanced, setLastEnhanced] = React.useState<{
    slot: EnhancedSlot;
    targetId: string;
    splitMode: boolean;
  } | null>(null);

  React.useEffect(() => {
    if (isEnhancedSlot(rail.slot)) {
      setLastEnhanced({
        slot: rail.slot,
        targetId: rail.targetId,
        splitMode: rail.splitMode,
      });
    } else if (!isMobile) {
      setLastEnhanced(null);
    }
  }, [isMobile, rail.slot, rail.splitMode, rail.targetId]);

  const active = isEnhancedSlot(rail.slot)
    ? { slot: rail.slot, targetId: rail.targetId, splitMode: rail.splitMode }
    : isMobile
      ? lastEnhanced
      : null;

  const shouldAttach = Boolean(active);

  React.useLayoutEffect(() => {
    if (!shouldAttach || typeof document === 'undefined') {
      setPortalEl(null);
      return undefined;
    }

    let mountedHost: HTMLElement | null = null;
    let node: HTMLDivElement | null = null;
    let hiddenSiblings: Array<{ el: HTMLElement; prevDisplay: string }> = [];
    let observer: MutationObserver | null = null;

    const restoreHidden = (): void => {
      for (const item of hiddenSiblings) {
        item.el.style.display = item.prevDisplay;
      }
      hiddenSiblings = [];
    };

    const syncHiddenSiblings = (host: HTMLElement, portalNode: HTMLElement): void => {
      for (const child of Array.from(host.children)) {
        if (child === portalNode || !(child instanceof HTMLElement)) continue;
        if (child.style.display === 'none') continue;
        hiddenSiblings.push({ el: child, prevDisplay: child.style.display });
        child.style.display = 'none';
      }
    };

    const attach = (): boolean => {
      const host = findRightRailBodyContainer(isMobile);
      if (!host) return false;
      if (mountedHost === host && node && node.parentNode === host) {
        syncHiddenSiblings(host, node);
        return true;
      }

      restoreHidden();
      if (mountedHost && node && node.parentNode === mountedHost) {
        mountedHost.removeAttribute('data-v2-rail-enhanced');
        mountedHost.removeChild(node);
      }
      mountedHost = host;
      node = document.createElement('div');
      node.dataset.v2RailPortal = 'true';
      node.className = 'h-full';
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
        }
      });
      observer.observe(document.body, { childList: true, subtree: true });
    }

    return () => {
      observer?.disconnect();
      restoreHidden();
      if (mountedHost) {
        mountedHost.removeAttribute('data-v2-rail-enhanced');
        if (node && node.parentNode === mountedHost) {
          mountedHost.removeChild(node);
        }
      }
      setPortalEl(null);
    };
  }, [isMobile, rail.slot, rail.splitMode, shouldAttach]);

  if (!active || !portalEl) return null;

  const effectiveSplit = !isMobile && active.splitMode && isWide;
  const content =
    active.slot === 'runtime' ? (
      <SessionRuntimeDrawer targetId={active.targetId} />
    ) : active.slot === 'branch' ? (
      <BranchSplitPane originTopicId={active.targetId} />
    ) : (
      <TopicContextDrawer
        topicId={active.targetId}
        closeOverlayOnNavigate={!effectiveSplit}
      />
    );

  return createPortal(content, portalEl);
}
