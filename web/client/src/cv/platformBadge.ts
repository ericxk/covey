/** 平台浮标在不在：托管平台在页面右下角悬浮的那颗胶囊（平台工具包画的，挂在 #root 下、不在 .cv 里）。
 *  用户在它的菜单里点“不再展示”以后，它从页面上整个卸掉，本机浏览器一直记着；换设备、换浏览器才会再出来。
 *
 *  只读：不碰平台自己的存储，也不为它抬高任何东西（以前量它的高度把输入框整块抬高 52px、把底栏往左挤 116px，用户点掉它之前一直白占着）。
 *  它在的时候 Shell 给 .cv 挂 has-plat-badge，贴在右下角的按钮在自己那一行里往左让开；点掉它，类就摘了，当场回到满宽。 */
import { useSyncExternalStore } from 'react';

/** 平台浮标的根节点：电脑上是 …-watermark，手机视口是 …-watermark-mobile */
export const BADGE_SELECTOR = '[data-custom-element$="-watermark"], [data-custom-element$="-watermark-mobile"]';

/** #root 下现在有没有平台浮标 */
export function badgeIn(root: ParentNode | null): boolean {
  return !!root?.querySelector(BADGE_SELECTOR);
}

let badgeNow = false;
const badgeSubs = new Set<() => void>();
let badgeObserver: MutationObserver | null = null;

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

function subscribeBadge(cb: () => void): () => void {
  badgeSubs.add(cb);
  if (badgeSubs.size === 1 && typeof document !== 'undefined') {
    badgeNow = readBadgeNow();
    const root: HTMLElement | null = document.getElementById('root');
    if (root && typeof MutationObserver !== 'undefined') {
      badgeObserver = new MutationObserver(syncBadge);
      badgeObserver.observe(root, { childList: true, subtree: true });
    }
  }
  return () => {
    badgeSubs.delete(cb);
    if (badgeSubs.size === 0 && badgeObserver) {
      badgeObserver.disconnect();
      badgeObserver = null;
    }
  };
}

/** 平台浮标在不在（全站共享单个 MutationObserver，Shell 与 Composer 同源零重复监听） */
export function useBadgeOn(): boolean {
  return useSyncExternalStore(subscribeBadge, () => badgeNow, () => false);
}
