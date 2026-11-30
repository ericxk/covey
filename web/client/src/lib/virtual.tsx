/* 长列表只画看得见的那一段（T1081，@tanstack/react-virtual）：话题列表 959 行、长对话几百轮、大厅几百条，以前一次全画出来，
 * 手机上进大厅一次 10 秒以上的长任务。这里包一层，业务组件只认 VirtualRows：
 * - 列表在一个已有的滚动区里（scroller），上面可以有别的东西（搜索框、总览卡）：按列表在滚动区里的位置算 scrollMargin；
 * - 每行自己挂 measure（ref）和 data-index，量真实高度（动态高度）；行仍是同一个父元素下的兄弟，`.row + .row` 这类样式照旧；
 * - 少于 min 行不虚拟化（小列表直接画，省得多一层）。
 * 换成别的实现（或退回全画）只改这个文件。 */
import React, { useLayoutEffect, useRef, useState } from 'react';
import { useVirtualizer, type Virtualizer } from '@tanstack/react-virtual';

export interface RowProps {
  /** 挂到行的根元素上：量高度 */
  ref: (el: Element | null) => void;
  'data-index': number;
}

/** 列表顶在滚动区内容里的位置（和滚动区滚到哪无关） */
function offsetIn(el: HTMLElement, scroller: HTMLElement): number {
  return el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
}

export function VirtualRows<T>({
  items, scroller, estimate, keyOf, row, min = 40, overscan = 8, className, style, onVirtualizer,
}: {
  items: readonly T[];
  scroller: React.RefObject<HTMLElement | null>;
  estimate: (item: T, i: number) => number;
  keyOf: (item: T, i: number) => string;
  /** 画一行：虚拟化时 p 是要挂在行根元素上的 ref 和 data-index；不虚拟化时 p 是 null */
  row: (item: T, i: number, p: RowProps | null) => React.ReactNode;
  min?: number;
  overscan?: number;
  className?: string;
  style?: React.CSSProperties;
  /** 外面要跳到某一行时拿虚拟器（scrollToIndex） */
  onVirtualizer?: (v: Virtualizer<HTMLElement, Element> | null) => void;
}): React.ReactElement {
  const on: boolean = items.length >= min;
  if (!on) {
    return (
      <div className={className} style={style}>
        {items.map((it: T, i: number) => <React.Fragment key={keyOf(it, i)}>{row(it, i, null)}</React.Fragment>)}
      </div>
    );
  }
  return <Virtual items={items} scroller={scroller} estimate={estimate} keyOf={keyOf} row={row} overscan={overscan} className={className} style={style} onVirtualizer={onVirtualizer} />;
}

function Virtual<T>({
  items, scroller, estimate, keyOf, row, overscan, className, style, onVirtualizer,
}: {
  items: readonly T[];
  scroller: React.RefObject<HTMLElement | null>;
  estimate: (item: T, i: number) => number;
  keyOf: (item: T, i: number) => string;
  row: (item: T, i: number, p: RowProps | null) => React.ReactNode;
  overscan: number;
  className?: string;
  style?: React.CSSProperties;
  onVirtualizer?: (v: Virtualizer<HTMLElement, Element> | null) => void;
}): React.ReactElement {
  const box = useRef<HTMLDivElement>(null);
  const [margin, setMargin] = useState<number>(0);
  const v = useVirtualizer<HTMLElement, Element>({
    count: items.length,
    getScrollElement: () => scroller.current,
    estimateSize: (i: number) => estimate(items[i], i),
    getItemKey: (i: number) => keyOf(items[i], i),
    overscan,
    scrollMargin: margin,
    initialRect: { width: 0, height: typeof window === 'undefined' ? 800 : window.innerHeight },
  });
  // 列表上面的东西变高变矮（总览卡收起、搜索框换行）：重算列表在滚动区里的位置
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    const sc: HTMLElement | null = scroller.current;
    if (!el || !sc) return undefined;
    const put = (): void => {
      const m: number = Math.round(offsetIn(el, sc));
      setMargin((cur: number) => (Math.abs(cur - m) < 1 ? cur : m));
    };
    put();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(put);
    const first: Element | null = sc.firstElementChild;
    if (first) ro.observe(first);
    ro.observe(sc);
    return () => ro.disconnect();
  }, [scroller]);
  useLayoutEffect(() => {
    onVirtualizer?.(v);
    return () => onVirtualizer?.(null);
  }, [v, onVirtualizer]);
  const vis = v.getVirtualItems();
  const top: number = vis.length ? vis[0].start - margin : 0;
  return (
    <div ref={box} className={className} style={{ ...style, height: v.getTotalSize(), position: 'relative' }}>
      <div style={{ position: 'absolute', top: 0, left: 0, right: 0, transform: `translateY(${top}px)`, display: 'flex', flexDirection: 'column' }}>
        {vis.map((vi) => (
          <React.Fragment key={vi.key}>{row(items[vi.index], vi.index, { ref: v.measureElement, 'data-index': vi.index })}</React.Fragment>
        ))}
      </div>
    </div>
  );
}
