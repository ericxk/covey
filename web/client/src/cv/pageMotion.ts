/** 切页的方向和软键盘（T1002 第二期，用户选的；T1081 收短）。
 *
 * 切页：手机上进有返回键的二级页（话题、专项详情）从右推入，返回从左推回来（0.14 秒、起点不透明，内容一出来就看得清）；
 * 底部标签栏之间（看板、大厅、专项、设置……）瞬切不动（以前淡入 0.18 秒，从全透明开始，点了要等它）；
 * 电脑上只做很轻的淡入。只动新页面（transform、透明度），旧页面照旧当场换掉：不拍快照、不依赖浏览器的 View Transitions，
 * 飞书内置浏览器、旧版 Safari 都一样。同一页里换页签（电脑上设置的各页、专项的简报和对话）不动；手机的设置首页是列表，点进一类算进二级页（T1022）。
 * 系统开了“减少动态效果”时不动。
 *
 * 软键盘：iOS（Safari、飞书内置浏览器）弹出键盘时不缩布局视口，只缩可视区，还会把整页往上推，页头被顶出屏幕；
 * 安卓 Chrome 默认也只缩可视区，输入框被键盘盖住。键盘开着（有输入框在打字、可视区比窗口矮一截、没在捏合缩放）时，
 * 把工作台的高和上沿对齐到可视区（--app-h、--app-top，feel.css），收起再还原。
 */
import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';

type Motion = 'push' | 'back' | 'fade' | 'none';

/** 二级页：有返回键的话题页和专项详情（`/projects/<key>` 和它下面的页签） */
const SECOND = /^\/(topics|projects)\/[^/]+/u;

/** 手机上另有几种二级页（T1022：手机的设置首页是一张列表，点一类进去是带返回键的一页；周期任务从设置列表进；搜索从话题页进）。
 *  电脑上设置是左边一列分类、右边内容，换分类是同一页换页签，不算 */
const PHONE_SECOND = /^\/(settings\/[^/]+|schedules|search)/u;

/** 同一页（不动）的判断用的“哪一页”：二级页按到 key 为止，一级页按第一段 */
function pageOf(path: string, phone: boolean): string {
  const m: RegExpMatchArray | null = path.match(SECOND) ?? (phone ? path.match(PHONE_SECOND) : null);
  return m ? m[0] : `/${path.split('/')[1] ?? ''}`;
}

const isSecond = (path: string, phone: boolean): boolean => SECOND.test(path) || (phone && PHONE_SECOND.test(path));

/** 从 from 切到 to 怎么动（纯函数，单测见 web/scripts/page-motion.test.mjs）。backward：在历史记录里往回走（后退） */
export function motionOf(from: string, to: string, backward: boolean, phone: boolean): Motion {
  if (pageOf(from, phone) === pageOf(to, phone)) return 'none';
  if (!phone) return 'fade';
  const fromSecond: boolean = isSecond(from, phone);
  const toSecond: boolean = isSecond(to, phone);
  if (backward) return fromSecond || toSecond ? 'back' : 'none';
  if (toSecond) return 'push';
  // 从二级页往上走（返回键在没有上一页时跳到固定的上一级）也是“回去”
  if (fromSecond) return 'back';
  // 底栏一级页之间瞬切（T1081，配合保活池：切回去就是原来那一页）
  return 'none';
}

/** React Router 在 history.state 里记的第几条；拿不到是 null */
function historyIdx(): number | null {
  const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof idx === 'number' ? idx : null;
}

/** 二级页推入、推回多久（T1081：以前 260 毫秒、从 0.4 透明开始；二期再缩到 100 毫秒、只推 10%） */
export const PUSH_MS = 100;
/** 电脑切页淡入多久、从多透明开始（以前 120 毫秒、从全透明开始） */
export const FADE_MS = 90;
export const FRAMES: Record<Exclude<Motion, 'none'>, Keyframe[]> = {
  push: [{ transform: 'translate3d(10%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
  back: [{ transform: 'translate3d(-8%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
  fade: [{ opacity: 0.6 }, { opacity: 1 }],
};

/** 主栏换页时按方向动一下：挂在主栏上（`ref`），新页面画好、浏览器还没画这一帧之前起动画 */
export function usePageMotion<T extends HTMLElement>(phone: boolean): RefObject<T | null> {
  const ref = useRef<T | null>(null);
  const loc = useLocation();
  const how = useNavigationType();
  const last = useRef<string>(loc.pathname);
  const lastIdx = useRef<number | null>(historyIdx());
  useLayoutEffect(() => {
    const from: string = last.current;
    last.current = loc.pathname;
    const idx: number | null = historyIdx();
    const backward: boolean = how === 'POP' && (idx === null || lastIdx.current === null ? true : idx < lastIdx.current);
    lastIdx.current = idx;
    const el: T | null = ref.current;
    if (!el || from === loc.pathname || typeof el.animate !== 'function') return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const m: Motion = motionOf(from, loc.pathname, backward, phone);
    // 电脑上的 fade 不再真动（T1081 二期：以前每次切页给整块主栏跑 90 毫秒透明度动画，把主栏提成全屏合成层），电脑瞬切
    if (m === 'none' || (m === 'fade' && !phone)) return;
    for (const a of el.getAnimations()) if (a.id === 'cv-page') a.cancel();
    const a: Animation = el.animate(FRAMES[m], m === 'fade'
      ? { duration: FADE_MS, easing: 'ease-out' }
      : { duration: PUSH_MS, easing: 'cubic-bezier(.22,1,.36,1)' });
    a.id = 'cv-page';
  }, [loc.pathname, how, phone]);
  return ref;
}

const EDITABLE = 'input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=button]):not([type=submit]), textarea, select, [contenteditable=true]';

/** 手机端二级聊天页（带返回键的话题页与专项详情页，不含 /projects 列表页）隐藏底部导航栏，释放输入与对话高度 */
export const hidePhoneTabs = (pathname: string): boolean => pathname.startsWith('/topics/') || pathname.startsWith('/projects/');

export interface KeyboardFitView {
  height: number;
  offsetTop: number;
  scale: number;
}

export interface KeyboardFitResult {
  open: boolean;
  height: string;
  top: string;
}

/** 根据可视视口推算软键盘是否弹起以及工作台应锁定的高和上沿（纯函数，供单测） */
export function keyboardFitState(typing: boolean, innerHeight: number, vv: KeyboardFitView): KeyboardFitResult {
  const open: boolean = typing && Math.abs(vv.scale - 1) < 0.01 && innerHeight - vv.height > 80;
  if (!open) return { open: false, height: '', top: '' };
  return { open: true, height: `${Math.round(vv.height)}px`, top: `${Math.round(Math.max(0, vv.offsetTop))}px` };
}

/** 键盘开着时工作台对齐可视区（只在手机布局）：同步挂 kb-open 类收起大厅等一级页底部导航栏，收起后恢复 */
export function useKeyboardFit(phone: boolean): void {
  useEffect(() => {
    const vv: VisualViewport | null | undefined = window.visualViewport;
    if (!phone || !vv) return undefined;
    // 写在工作台（.cv）上，不写 html 根（T1081：根上的变量一变，整棵树都要重算样式）；一帧最多写一次，值没变不写
    const host = (): HTMLElement | null => document.querySelector<HTMLElement>('.cv');
    let last = '';
    let raf = 0;
    const clear = (): void => {
      const el: HTMLElement | null = host();
      el?.classList.remove('kb-open');
      if (!last) return;
      last = '';
      el?.style.removeProperty('--app-h');
      el?.style.removeProperty('--app-top');
    };
    const apply = (): void => {
      raf = 0;
      const typing: boolean = !!document.activeElement?.matches?.(EDITABLE);
      const st: KeyboardFitResult = keyboardFitState(typing, window.innerHeight, vv);
      if (!st.open) {
        clear();
        return;
      }
      const next = `${st.height}|${st.top}`;
      const el: HTMLElement | null = host();
      if (!el) return;
      el.classList.add('kb-open');
      if (next === last) return;
      last = next;
      el.style.setProperty('--app-h', st.height);
      el.style.setProperty('--app-top', st.top);
    };
    const fit = (): void => {
      if (!raf) raf = window.requestAnimationFrame(apply);
    };
    vv.addEventListener('resize', fit);
    vv.addEventListener('scroll', fit);
    document.addEventListener('focusin', fit);
    document.addEventListener('focusout', fit);
    fit();
    return () => {
      vv.removeEventListener('resize', fit);
      vv.removeEventListener('scroll', fit);
      document.removeEventListener('focusin', fit);
      document.removeEventListener('focusout', fit);
      if (raf) window.cancelAnimationFrame(raf);
      clear();
    };
  }, [phone]);
}

/** 不让整页缩放（用户反馈：“我能放大缩小，感觉页面还在动”）。入口 HTML 的 viewport 已写 user-scalable=no（飞书内置浏览器认），
 *  html 的 touch-action 只留滑动（安卓 Chrome 认）；这里补两处它们管不到的：iOS Safari 不理 user-scalable，捏合时会发它自己的
 *  gesturestart/gesturechange，拦掉就不放大；电脑上触控板两指捏合在浏览器里是带 Ctrl 的滚轮，拦掉就不缩放整页。
 *  键盘的 Ctrl/⌘ 加减号是浏览器自己的缩放，不拦（看不清时还能用）。 */
export function useNoZoom(): void {
  useEffect(() => {
    const stop = (e: Event): void => e.preventDefault();
    const pinch = (e: WheelEvent): void => {
      if (e.ctrlKey) e.preventDefault();
    };
    document.addEventListener('gesturestart', stop, { passive: false });
    document.addEventListener('gesturechange', stop, { passive: false });
    window.addEventListener('wheel', pinch, { passive: false });
    return () => {
      document.removeEventListener('gesturestart', stop);
      document.removeEventListener('gesturechange', stop);
      window.removeEventListener('wheel', pinch);
    };
  }, []);
}
