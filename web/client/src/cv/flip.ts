/** 列表里的东西挪位置时滑过去，不是一下跳过去（T1002）。
 *
 * 同步每秒一次：来了一件等你的事、一个话题做完，看板的卡、侧栏的行、右栏的最近交付就整体往下挪一截（实测 21~77px），
 * 正在看的东西从眼前跳走，像网页。这里盯着一个容器：容器里有东西变了（React 的哪一层画的都算，所以用 MutationObserver，
 * 它在浏览器画下一帧之前回调），就把选中的元素和上一次的位置比，挪了的先按回原位、再 200ms 滑到新位置；新出现的淡入。
 * 只动 transform 和透明度（docs/ui.md 第 9 节）；系统开了“减少动态效果”时不动；容器自己变大小（窗口、栏宽）只记新位置、不动。
 */
import { useEffect, useState } from 'react';
import { whenIdle } from '@client/src/lib/idle';
import { bootQuiet } from '@client/src/lib/bootQuiet';

/** 一次新冒出来超过这么多个（展开侧栏、展开“其余 N 个”、首屏整列换上），只记位置不动画（T1081 二期：侧栏展开一次起 80 多个动画，INP 592 毫秒） */
export const FLIP_MAX_ADDED = 8;
/** 这一批变化要不要动：上一次没有东西（刚展开、刚挂上）、一下冒出太多、冷启静默期里，都不动 */
export const flipAnimates = (before: number, added: number, quiet: boolean): boolean => before > 0 && added <= FLIP_MAX_ADDED && !quiet;

const MS = 200;

/** 自己点的那一下引起的挪动（置顶、取消置顶：置顶区多一行、少一行，T1173 用户反馈“钉一下画面抖一下”）：这段时间里的变化只记新位置、
 *  不滑动；点的那一行由调用方留在鼠标底下（PinBits.tsx keepInPlace） */
let stillUntil = 0;
export function holdStill(ms: number): void {
  if (typeof performance !== 'undefined') stillUntil = Math.max(stillUntil, performance.now() + ms);
}
const heldStill = (): boolean => typeof performance !== 'undefined' && performance.now() < stillUntil;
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

/** 两次挑出来的元素是不是同一批、同样的顺序（只改了字、没增删换序）：纯函数，单测见 web/scripts/flip.test.mjs */
export function sameOrder(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && a.every((x: unknown, i: number) => x === b[i]);
}

/**
 * 返回的是回调 ref：挂到容器上（`ref={flip}`），容器换了、晚一点才挂上都接得上。
 * T1081：以前容器里每变一点（含“等了 N 分钟”这种字）就当场把所有元素量一遍（强制同步布局）。现在同一帧里的变化并成一次、
 * 放到下一帧画之前（rAF）再量；只有条目增删、换了顺序才量了比、起动画；只改了字的，等浏览器空闲时（布局已经算好了）顺手记下新位置。
 * 系统开了“减少动态效果”时什么都不做。
 */
export function useFlip<T extends HTMLElement>(selector: string, enabled = true): (node: T | null) => void {
  const [box, setBox] = useState<T | null>(null);
  useEffect(() => {
    if (!enabled || !box || typeof MutationObserver === 'undefined' || typeof box.animate !== 'function') return undefined;
    const still: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    if (still) return undefined;
    const pick = (): Element[] => [...box.querySelectorAll(selector)];
    let lastEls: Element[] = pick();
    let last: Map<Element, number> = offsets(box, lastEls);
    let raf = 0;
    let animate = false;
    let cancelIdle: (() => void) | null = null;
    const remeasure = (): void => {
      cancelIdle = null;
      lastEls = pick();
      last = offsets(box, lastEls);
    };
    const settle = (): void => {
      raf = 0;
      const els: Element[] = pick();
      if (sameOrder(lastEls, els)) {
        // 只改了字或大小：不动画，空闲时记下新位置
        if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
        animate = false;
        return;
      }
      cancelIdle?.();
      cancelIdle = null;
      // 正在滑的先停下，量到的才是它真正的位置
      for (const el of els) for (const a of el.getAnimations()) if (a.id === ID) a.cancel();
      const now: Map<Element, number> = offsets(box, els);
      const added: number = els.reduce((n: number, el: Element) => (last.has(el) ? n : n + 1), 0);
      if (animate && flipAnimates(lastEls.length, added, bootQuiet() || heldStill())) {
        for (const { el, dy } of moves(last, now, Math.max(box.clientHeight, 400) * 1.5)) {
          const a: Animation = dy === null
            ? el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: MS, easing: 'ease-out' })
            : el.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: MS, easing: EASE });
          a.id = ID;
        }
      }
      animate = false;
      lastEls = els;
      last = now;
    };
    const later = (anim: boolean): void => {
      animate = animate || anim;
      if (!raf) raf = window.requestAnimationFrame(settle);
    };
    const mo = new MutationObserver(() => later(true));
    mo.observe(box, { childList: true, subtree: true, characterData: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
    });
    ro?.observe(box);
    return () => {
      mo.disconnect();
      ro?.disconnect();
      if (raf) window.cancelAnimationFrame(raf);
      cancelIdle?.();
    };
  }, [box, selector, enabled]);
  return setBox;
}
