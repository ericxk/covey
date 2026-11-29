/** 列表里的东西挪位置时滑过去，不是一下跳过去（T1002）。
 *
 * 同步每秒一次：来了一件等你的事、一个话题做完，看板的卡、侧栏的行、右栏的最近交付就整体往下挪一截（实测 21~77px），
 * 正在看的东西从眼前跳走，像网页。这里盯着一个容器：容器里有东西变了（React 的哪一层画的都算，所以用 MutationObserver，
 * 它在浏览器画下一帧之前回调），就把选中的元素和上一次的位置比，挪了的先按回原位、再 200ms 滑到新位置；新出现的淡入。
 * 只动 transform 和透明度（docs/ui.md 第 9 节）；系统开了“减少动态效果”时不动；容器自己变大小（窗口、栏宽）只记新位置、不动。
 */
import { useEffect, useState } from 'react';

const MS = 200;
const EASE = 'cubic-bezier(.22,1,.36,1)';
const ID = 'cv-flip';

/** 元素在容器内容里的纵向位置（和容器自己滚到哪、整页滚到哪无关） */
function offsets(box: HTMLElement, els: Element[]): Map<Element, number> {
  const base: number = box.getBoundingClientRect().top - box.scrollTop;
  const out = new Map<Element, number>();
  for (const el of els) out.set(el, el.getBoundingClientRect().top - base);
  return out;
}

/** 位置变化里哪些要动、怎么动：纯函数，单测见 web/scripts/flip.test.mjs */
export function moves(before: Map<Element, number>, after: Map<Element, number>, limit: number): { el: Element; dy: number | null }[] {
  const out: { el: Element; dy: number | null }[] = [];
  for (const [el, y] of after) {
    const was: number | undefined = before.get(el);
    if (was === undefined) out.push({ el, dy: null });
    else if (Math.abs(was - y) >= 2 && Math.abs(was - y) <= limit) out.push({ el, dy: was - y });
  }
  return out;
}

/** 返回的是回调 ref：挂到容器上（`ref={flip}`），容器换了、晚一点才挂上都接得上 */
export function useFlip<T extends HTMLElement>(selector: string): (node: T | null) => void {
  const [box, setBox] = useState<T | null>(null);
  useEffect(() => {
    if (!box || typeof MutationObserver === 'undefined' || typeof box.animate !== 'function') return undefined;
    const still: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    const pick = (): Element[] => [...box.querySelectorAll(selector)];
    let last: Map<Element, number> = offsets(box, pick());
    const settle = (animate: boolean): void => {
      const els: Element[] = pick();
      // 正在滑的先停下，量到的才是它真正的位置
      for (const el of els) for (const a of el.getAnimations()) if (a.id === ID) a.cancel();
      const now: Map<Element, number> = offsets(box, els);
      if (animate) {
        for (const { el, dy } of moves(last, now, Math.max(box.clientHeight, 400) * 1.5)) {
          const a: Animation = dy === null
            ? el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: MS, easing: 'ease-out' })
            : el.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: MS, easing: EASE });
          a.id = ID;
        }
      }
      last = now;
    };
    const mo = new MutationObserver(() => settle(!still));
    mo.observe(box, { childList: true, subtree: true, characterData: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => settle(false));
    ro?.observe(box);
    return () => {
      mo.disconnect();
      ro?.disconnect();
    };
  }, [box, selector]);
  return setBox;
}
