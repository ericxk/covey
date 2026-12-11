/** 平台浮标在不在：托管平台在页面右下角悬浮的那颗胶囊（平台工具包画的，挂在 #root 下、不在 .cv 里）。
 *  用户在它的菜单里点“不再展示”以后，它从页面上整个卸掉，本机浏览器一直记着；换设备、换浏览器才会再出来。
 *
 *  只读：不碰平台自己的存储，也不为它抬高任何东西（以前量它的高度把输入框整块抬高 52px、把底栏往左挤 116px，用户点掉它之前一直白占着）。
 *  它在的时候 Shell 给 .cv 挂 has-plat-badge，贴在右下角的按钮在自己那一行里往左让开；点掉它，类就摘了，当场回到满宽。 */
import { useSyncExternalStore } from 'react';

/** 平台浮标的根节点：电脑上是 …-watermark，手机视口是 …-watermark-mobile */
export const BADGE_SELECTOR = '[data-custom-element$="-watermark"], [data-custom-element$="-watermark-mobile"]';

/** #root 下现在有没有平台浮标（只扫非 .cv 宿主分支，避免触发整棵工作台 DOM 查询） */
export function badgeIn(root: ParentNode | null): boolean {
  if (!root) return false;
  if ('children' in root && root.children) {
    const list = root.children;
    for (let i = 0; i < list.length; i += 1) {
      const child: Element = list[i];
      if (child.classList?.contains('cv')) continue;
      if (child.matches?.(BADGE_SELECTOR) || child.querySelector?.(BADGE_SELECTOR)) return true;
    }
    return false;
  }
  return !!root.querySelector(BADGE_SELECTOR);
}

let badgeNow = false;
const badgeSubs = new Set<() => void>();
let badgeObserver: MutationObserver | null = null;
const siblingObservers = new Map<Element, MutationObserver>();

function readBadgeNow(): boolean {
  if (typeof document === 'undefined') return false;
  return badgeIn(document.getElementById('root'));
}

function syncBadge(): void {
  const next: boolean = readBadgeNow();
  if (next === badgeNow) return;
  badgeNow = next;
  badgeSubs.forEach((fn: () => void) => fn());
}

/** 仅对 #root 下的非 .cv 宿主子节点挂 subtree 监听，彻底隔离 .cv 内部虚拟列表/对话高频 DOM 变更 */
function syncSiblingObservers(root: HTMLElement): void {
  const keep = new Set<Element>();
  for (let i = 0; i < root.children.length; i += 1) {
    const child: Element = root.children[i];
    if (child.classList.contains('cv')) continue;
    keep.add(child);
    if (!siblingObservers.has(child)) {
      const ob = new MutationObserver(syncBadge);
      ob.observe(child, { childList: true, subtree: true });
      siblingObservers.set(child, ob);
    }
  }
  for (const [el, ob] of siblingObservers) {
    if (!keep.has(el)) {
      ob.disconnect();
      siblingObservers.delete(el);
    }
  }
}

function subscribeBadge(cb: () => void): () => void {
  badgeSubs.add(cb);
  if (badgeSubs.size === 1 && typeof document !== 'undefined') {
    badgeNow = readBadgeNow();
    const root: HTMLElement | null = document.getElementById('root');
    if (root && typeof MutationObserver !== 'undefined') {
      syncSiblingObservers(root);
      badgeObserver = new MutationObserver(() => {
        syncSiblingObservers(root);
        syncBadge();
      });
      badgeObserver.observe(root, { childList: true, subtree: false });
    }
  }
  return () => {
    badgeSubs.delete(cb);
    if (badgeSubs.size === 0) {
      badgeObserver?.disconnect();
      badgeObserver = null;
      for (const ob of siblingObservers.values()) ob.disconnect();
      siblingObservers.clear();
    }
  };
}

/** 平台浮标在不在（全站共享单个 MutationObserver，Shell 与 Composer 同源零重复监听） */
export function useBadgeOn(): boolean {
  return useSyncExternalStore(subscribeBadge, () => badgeNow, () => false);
}
