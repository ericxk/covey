/** 显式的横滑框（手机端重构第 2 批，cv/m/ 原语之一）：代码块、宽表格、筛选条、日期条这类本来就要横着滑的东西放进来。
 *
 * - 标 data-hscroll：手机矩阵的越界探针只放过它，别处能横着滚就报。
 * - 两头还有藏着的内容时那一头渐隐（gesture.ts 的 hscrollFade），一眼看得出还能滑；滑到头就不隐。
 * - 横向滑到头不把手势传给外层（不会带着整页或飞书的左右返回手势走）。
 * 样式在 primitives.css 的 HScroll 一节。 */
import React, { useCallback, useEffect, useRef } from 'react';
import { hscrollFade } from './gesture';

export const HScroll: React.FC<{
  className?: string;
  /** 读屏念的名字（这块横滑的是什么） */
  label?: string;
  children: React.ReactNode;
}> = ({ className, label, children }) => {
  const ref = useRef<HTMLDivElement | null>(null);
  // 渐隐只写在元素的属性上（data-fade），不进 React 状态：滑动时不重画里面的内容
  const mark = useCallback((): void => {
    const el: HTMLDivElement | null = ref.current;
    if (!el) return;
    const f = hscrollFade(el.scrollLeft, el.clientWidth, el.scrollWidth);
    const next: string = `${f.start ? 'start' : ''}${f.start && f.end ? ' ' : ''}${f.end ? 'end' : ''}`;
    if (el.dataset.fade !== next) el.dataset.fade = next;
  }, []);
  useEffect(() => {
    const el: HTMLDivElement | null = ref.current;
    if (!el) return undefined;
    let raf = 0;
    const schedule = (): void => {
      if (raf) return;
      raf = window.requestAnimationFrame(() => {
        raf = 0;
        mark();
      });
    };
    mark();
    const ro = new ResizeObserver(schedule);
    ro.observe(el);
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => {
      ro.disconnect();
      if (raf) window.cancelAnimationFrame(raf);
    };
  }, [mark]);
  return (
    <div className={`m-hs${className ? ` ${className}` : ''}`} data-hscroll="" ref={ref} onScroll={mark} role={label ? 'region' : undefined} aria-label={label}>
      {children}
    </div>
  );
};
