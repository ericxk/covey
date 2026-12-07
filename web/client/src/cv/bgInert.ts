/**
 * 模态弹层背景锁定（引用计数）：Sheet / Modal / Lightbox 打开时给背景主容器（.cv > .app）设 inert 与 aria-hidden，
 * 防止 iOS 软键盘工具条串焦到背景输入框，也避免嵌套弹层关闭其中一层时把背景提前解锁。
 */
import { useEffect } from 'react';

export interface InertTarget {
  inert: boolean;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
}

export interface InertLockController {
  acquire(): () => void;
  depth(): number;
}

/** 创建可单测的背景 inert 引用计数锁 */
export function createBackgroundInertLock(resolveTarget: () => InertTarget | null): InertLockController {
  let count = 0;
  let lockedEl: InertTarget | null = null;

  const apply = (on: boolean): void => {
    const el: InertTarget | null = on ? resolveTarget() : (lockedEl ?? resolveTarget());
    if (!el) return;
    el.inert = on;
    if (on) {
      el.setAttribute('aria-hidden', 'true');
      lockedEl = el;
    } else {
      el.removeAttribute('aria-hidden');
      lockedEl = null;
    }
  };

  return {
    acquire(): () => void {
      let released = false;
      count += 1;
      if (count === 1) apply(true);
      return (): void => {
        if (released) return;
        released = true;
        count = Math.max(0, count - 1);
        if (count === 0) apply(false);
      };
    },
    depth: (): number => count,
  };
}

const defaultLock: InertLockController = createBackgroundInertLock(() => {
  if (typeof document === 'undefined') return null;
  return document.querySelector<HTMLElement>('.cv > .app');
});

/** 模态弹层打开期间锁定背景主容器，关闭或卸载时自动释放 */
export function useBackgroundInert(active: boolean): void {
  useEffect(() => {
    if (!active) return undefined;
    return defaultLock.acquire();
  }, [active]);
}
