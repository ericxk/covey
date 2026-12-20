/**
 * v2/src/ui 纯函数逻辑：动效原语算法、单帧主题切换、计数与分段选择取值。
 */

export const AUTO_FOLD_MS = 2600;
export const THEME_SWITCHING = 'v2-theme-switching';

export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/**
 * 切深浅色单帧干净重绘：挂上 v2-theme-switching 暂停全部过渡，换完主题立即强制重算，两帧后摘除。
 */
export function switchTheme(apply: () => void): void {
  if (typeof document === 'undefined' || prefersReducedMotion()) {
    apply();
    return;
  }
  const root: HTMLElement = document.documentElement;
  root.classList.add(THEME_SWITCHING);
  try {
    apply();
    void getComputedStyle(root).getPropertyValue('--v2-bg');
  } finally {
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove(THEME_SWITCHING)));
  }
}

export function glideOffset(rowTop: number, boxTop: number, scrollTop: number): number {
  return Math.round(rowTop - boxTop + scrollTop);
}

export function slideDirection(prev: number, next: number): 'up' | 'down' {
  return next >= prev ? 'up' : 'down';
}

export type OdometerPart = { digit: number } | { text: string };

export function odometerParts(value: number | string): OdometerPart[] {
  return [...String(value)].map((ch) => (/^\d$/u.test(ch) ? { digit: Number(ch) } : { text: ch }));
}

export function segmentedPick(next: readonly string[], value: string): string | null {
  const picked: string | undefined = next.find((v) => v !== value);
  return picked === undefined ? null : picked;
}

export function countText(count: number): string {
  return count > 99 ? '99+' : String(Math.max(0, Math.trunc(count)));
}
