/**
 * 浮层开着时的收起和焦点（useFloatingPop 和用它的菜单共用）：点外面、按 Esc 收起，浮层里按 Tab 不出去。
 * 只碰 document 和传进来的元素，不依赖 React，单测用假 document 跑（scripts/desktop-v3.test.mjs）。
 */
import type { RefObject } from 'react';

/**
 * 浮层开着时挂在 document 上的两条，返回摘掉它们的函数：点浮层和触发钮以外的地方收起；按 Esc 收起。
 * Esc 收起时标记已处理（preventDefault）：焦点不在浮层里（点了浮层里不能聚焦的字、Tab 出去了）时 Esc 只走到这里，
 * 不标记的话，后面只看 defaultPrevented 的 Esc 监听（比如对话区挂在 window 上的双击 Esc 停止）会把同一下再算一次。组字时的 Esc 是取消候选词，不收；
 * 分屏时只有聚焦的窗格收。
 */
export function watchPopDismiss({ triggerRef, popRef, onClose, paneFocused }: {
  triggerRef: RefObject<HTMLElement | null>;
  popRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  paneFocused: boolean;
}): () => void {
  const away = (e: PointerEvent): void => {
    const target = e.target as Node | null;
    if (!target) return;
    if (triggerRef.current?.contains(target) || popRef.current?.contains(target)) return;
    onClose();
  };
  const esc = (e: KeyboardEvent): void => {
    if (e.key === 'Escape' && !e.isComposing && paneFocused) {
      e.preventDefault();
      onClose();
    }
  };
  document.addEventListener('pointerdown', away, true);
  document.addEventListener('keydown', esc);
  return () => {
    document.removeEventListener('pointerdown', away, true);
    document.removeEventListener('keydown', esc);
  };
}

/** 浮层里能用 Tab 走到的 */
const TABBABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * 浮层里按 Tab 不出去：在里面能聚焦的几处之间转圈（只有一处就留在它上面，焦点不在里面时拉回第一处），back 是 Shift+Tab。
 * 浮层里一处能聚焦的都没有时返回 false，交给调用方。
 */
export function keepTabInside(box: ParentNode | null, back: boolean): boolean {
  if (!box) return false;
  const items: HTMLElement[] = Array.from(box.querySelectorAll<HTMLElement>(TABBABLE)).filter((el: HTMLElement) => el.getClientRects().length > 0);
  if (!items.length) return false;
  const at: number = items.indexOf(document.activeElement as HTMLElement);
  const next: number = at < 0 ? (back ? items.length - 1 : 0) : (at + (back ? items.length - 1 : 1)) % items.length;
  items[next].focus();
  return true;
}
