/** 方向 B 底部切换面板（SwitcherSheet）轻量开关 store：
 *  独立于 SwitcherSheet 组件本体，让 Head.tsx、TabBar.tsx 与 Shell.tsx 首屏主包不强依赖 900 行面板树与搜索模块。 */
import { useSyncExternalStore } from 'react';

let switcherOpen = false;
let focusSearchSeq = 0;
const switcherSubs = new Set<() => void>();

const emitSwitcher = (): void => {
  switcherSubs.forEach((fn: () => void) => fn());
};

export function openSwitcher(opts?: { focusSearch?: boolean }): void {
  if (opts?.focusSearch) focusSearchSeq += 1;
  if (!switcherOpen) switcherOpen = true;
  emitSwitcher();
}

export function closeSwitcher(): void {
  if (!switcherOpen) return;
  switcherOpen = false;
  emitSwitcher();
}

export function toggleSwitcher(): void {
  switcherOpen = !switcherOpen;
  emitSwitcher();
}

export function getSwitcherFocusSeq(): number {
  return focusSearchSeq;
}

export function useSwitcherOpen(): boolean {
  return useSyncExternalStore(
    (cb: () => void) => {
      switcherSubs.add(cb);
      return () => switcherSubs.delete(cb);
    },
    () => switcherOpen,
  );
}
