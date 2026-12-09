/** 手机的底部弹层（cv/m/ 原语之一）：全站从下面升起来的面板都用它（成员列表、换配置、选模型、用量日历、
 * 工作空间、分享、底部切换器……）。
 *
 * - 后面一层遮罩，点遮罩、按 Esc、按住顶部把手往下拖、或正文滚到顶部（scrollTop <= 0）继续下滑都可平滑拉关；
 *   精读笔记这类边看边写的抽屉传 closeOnEscape={false}，按 Esc 不关，其余几种照旧；
 * - 正文下拉带 1.3 方向锁定（不误拦横滑）、正在选字保护与平滑阻尼回弹；
 * - 最高到可视区往下 48px（键盘开着时按 --app-h 算，不落到键盘后面）；里面自己竖着滚，滚到头不带着下面的页面；
 * - 底部只让出 Home 条（--sa-b），不为右下角的平台浮标抬高。主确认键放在浮标盖不到的地方，二选一：
 *   1. done：顶栏右上「完成」（左边「取消」、中间标题），iOS 的做法；
 *   2. foot：底部一行，主按钮贴左、「取消」紧跟在它右边，右边空着（实测浮标没点掉时两个按钮都 0% 被挡，比通栏矮 52px）。
 *   不给主按钮放在右下角的写法。
 * 挂在 .cv 下面（读得到主题颜色和令牌），不在页面里面（页面切换的动画会带着 fixed 的东西一起动）。样式在 primitives.css 的 Sheet 一节。 */
import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  beginSheetBodyDrag,
  hasActiveSelection,
  moveSheetBodyDrag,
  sheetDragClose,
  sheetDragOffset,
  sheetScrimOpacity,
  type SheetBodyDragState,
} from './gesture';
import { isDialogCoveredByHigherModal } from '../avatarPicker';
import { useBackgroundInert } from '../bgInert';

interface Act {
  label?: string;
  onClick: () => void;
  disabled?: boolean;
}

const NO_BODY_DRAG_SEL = 'input[type="range"], textarea, [contenteditable="true"], [data-sheet-no-drag]';
const POINTER_SKIP_SEL = 'button, a, input, select, textarea, label, [contenteditable="true"], [data-sheet-no-drag]';

/** 检查目标节点到弹层正文根路径上的全部竖向滚动容器是否均已滚到顶部 */
function allScrollAncestorsAtTop(target: EventTarget | null, boundary: HTMLElement): boolean {
  if (target instanceof Element && target.closest(NO_BODY_DRAG_SEL)) return false;
  let cur: Element | null = target instanceof Element ? target : boundary;
  while (cur) {
    if (cur instanceof HTMLElement) {
      const ov: string = window.getComputedStyle(cur).overflowY;
      const scrollable: boolean = (ov === 'auto' || ov === 'scroll' || ov === 'overlay')
        && cur.scrollHeight > cur.clientHeight + 1;
      if (scrollable && cur.scrollTop > 1) return false;
    }
    if (cur === boundary) break;
    cur = cur.parentElement;
  }
  return boundary.scrollTop <= 1;
}

function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
}

export const Sheet: React.FC<{
  open: boolean;
  onClose: () => void;
  /** 标题：顶栏中间那一行；没有顶栏时读屏用它 */
  title?: React.ReactNode;
  /** 顶栏右上的「完成」（主确认放这里时给） */
  done?: Act;
  /** 底部一行：主按钮贴左，「取消」紧跟在右边 */
  foot?: { primary: Act; cancel?: string };
  className?: string;
  scrimClassName?: string;
  /** 按 Esc 关不关，默认关；精读笔记这类写着东西的抽屉传 false */
  closeOnEscape?: boolean;
  children: React.ReactNode;
}> = ({ open, onClose, title, done, foot, className, scrimClassName, closeOnEscape = true, children }) => {
  const ref = useRef<HTMLDivElement | null>(null);
  const scrimRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const titleId: string = useId();
  const [entered, setEntered] = useState<boolean>(false);
  // 按下顶部把手的位置和时刻：松手时按拖了多远、多快决定关不关
  const drag = useRef<{ y: number; at: number; id: number } | null>(null);
  const springTimerRef = useRef<number>(0);
  const closeRef = useRef<() => void>(onClose);
  closeRef.current = onClose;
  const escCloseRef = useRef<boolean>(closeOnEscape);
  escCloseRef.current = closeOnEscape;
  useBackgroundInert(open);

  const clearSpring = (): void => {
    if (springTimerRef.current) {
      window.clearTimeout(springTimerRef.current);
      springTimerRef.current = 0;
    }
    ref.current?.classList.remove('is-spring');
    scrimRef.current?.classList.remove('is-spring');
  };

  const applyDragFrame = (offsetPx: number): void => {
    const sheetEl: HTMLDivElement | null = ref.current;
    const scrimEl: HTMLDivElement | null = scrimRef.current;
    if (!sheetEl) return;
    clearSpring();
    sheetEl.setAttribute('data-entered', '1');
    sheetEl.classList.add('is-entered', 'is-dragging');
    sheetEl.style.transform = offsetPx > 0 ? `translate3d(0,${offsetPx}px,0)` : '';
    if (scrimEl) {
      scrimEl.setAttribute('data-entered', '1');
      scrimEl.classList.add('is-entered', 'is-dragging');
      scrimEl.style.opacity = offsetPx > 0 ? String(sheetScrimOpacity(offsetPx, sheetEl.offsetHeight || 480)) : '';
    }
    setEntered(true);
  };

  const settleDrag = (shouldClose: boolean): void => {
    const sheetEl: HTMLDivElement | null = ref.current;
    const scrimEl: HTMLDivElement | null = scrimRef.current;
    if (sheetEl) sheetEl.classList.remove('is-dragging');
    if (scrimEl) scrimEl.classList.remove('is-dragging');
    if (shouldClose) {
      clearSpring();
      if (sheetEl) sheetEl.style.transform = '';
      if (scrimEl) scrimEl.style.opacity = '';
      closeRef.current();
      return;
    }
    const hadShift: boolean = Boolean(sheetEl && sheetEl.style.transform);
    if (hadShift && !prefersReducedMotion()) {
      clearSpring();
      sheetEl?.classList.add('is-spring');
      scrimEl?.classList.add('is-spring');
      springTimerRef.current = window.setTimeout(() => {
        springTimerRef.current = 0;
        sheetEl?.classList.remove('is-spring');
        scrimEl?.classList.remove('is-spring');
      }, 280);
    }
    if (sheetEl) sheetEl.style.transform = '';
    if (scrimEl) scrimEl.style.opacity = '';
  };

  // 首次入场动画完成后用 React 状态与 data-entered 双重锁定（animation:none），
  // 既防止下拉回弹移除 is-spring 后重播动画，也防止父组件（如 NoteSheet 切高度）更新 className 时冲掉入场锁定
  useEffect(() => {
    if (!open) {
      setEntered(false);
      return undefined;
    }
    const sheetEl: HTMLDivElement | null = ref.current;
    const scrimEl: HTMLDivElement | null = scrimRef.current;
    const lockSheet = (e?: AnimationEvent): void => {
      if (e && e.target !== sheetEl) return;
      sheetEl?.setAttribute('data-entered', '1');
      sheetEl?.classList.add('is-entered');
      setEntered(true);
    };
    const lockScrim = (e?: AnimationEvent): void => {
      if (e && e.target !== scrimEl) return;
      scrimEl?.setAttribute('data-entered', '1');
      scrimEl?.classList.add('is-entered');
    };
    sheetEl?.addEventListener('animationend', lockSheet);
    sheetEl?.addEventListener('animationcancel', lockSheet);
    scrimEl?.addEventListener('animationend', lockScrim);
    scrimEl?.addEventListener('animationcancel', lockScrim);
    const fallbackTimer: number = window.setTimeout(() => {
      lockSheet();
      lockScrim();
    }, 320);
    return () => {
      window.clearTimeout(fallbackTimer);
      sheetEl?.removeEventListener('animationend', lockSheet);
      sheetEl?.removeEventListener('animationcancel', lockSheet);
      scrimEl?.removeEventListener('animationend', lockScrim);
      scrimEl?.removeEventListener('animationcancel', lockScrim);
    };
  }, [open]);

  // 关的时候还给打开前聚焦的那个（按钮、输入框）；若抽屉内动作已显式把焦点移到外部目标（如输入框），不再抢回；
  // onClose 和 closeOnEscape 都走 ref，外层重渲染不重跑聚焦，避免抢走弹层内输入框焦点
  useEffect(() => {
    if (!open) return undefined;
    const back: Element | null = document.activeElement;
    const sheetEl: HTMLDivElement | null = ref.current;
    ref.current?.focus({ preventScroll: true });
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && escCloseRef.current && !e.defaultPrevented && !isDialogCoveredByHigherModal(ref.current)) {
        e.stopPropagation();
        closeRef.current();
      }
    };
    document.addEventListener('keydown', key);
    return () => {
      document.removeEventListener('keydown', key);
      const active: Element | null = document.activeElement;
      const shouldRestore: boolean = !active || active === document.body || Boolean(sheetEl && sheetEl.contains(active));
      if (shouldRestore && back instanceof HTMLElement && back.isConnected) back.focus({ preventScroll: true });
    };
  }, [open]);

  // 正文滚顶接管下拉关闭：原生 touchmove（non-passive）覆盖 iOS WebKit/飞书内置浏览器，非 touch pointer 覆盖鼠标/仿真
  useEffect(() => {
    if (!open) return undefined;
    const bodyEl: HTMLDivElement | null = bodyRef.current;
    if (!bodyEl) return undefined;

    let touchState: SheetBodyDragState | null = null;
    let touchId: number | null = null;
    let lastTouchY = 0;
    let pointerState: SheetBodyDragState | null = null;
    let activePointerId: number | null = null;
    let lastPointerY = 0;

    const onTouchStart = (e: TouchEvent): void => {
      if (e.touches.length !== 1) {
        if (touchState?.mode === 'drag') settleDrag(false);
        touchState = null;
        touchId = null;
        return;
      }
      const t = e.touches[0];
      const next = beginSheetBodyDrag({
        x: t.clientX,
        y: t.clientY,
        at: e.timeStamp,
        atTop: allScrollAncestorsAtTop(e.target, bodyEl),
        selecting: hasActiveSelection(window.getSelection?.()),
      });
      touchState = next;
      touchId = next ? t.identifier : null;
      lastTouchY = t.clientY;
    };

    const onTouchMove = (e: TouchEvent): void => {
      if (!touchState || touchId === null) return;
      if (e.touches.length !== 1) {
        const wasDragging = touchState.mode === 'drag';
        touchState = null;
        touchId = null;
        if (wasDragging) settleDrag(false);
        return;
      }
      const t = Array.from(e.touches).find((item) => item.identifier === touchId);
      if (!t) return;
      lastTouchY = t.clientY;
      const step = moveSheetBodyDrag(touchState, {
        x: t.clientX,
        y: t.clientY,
        at: e.timeStamp,
        atTop: allScrollAncestorsAtTop(e.target, bodyEl),
        selecting: hasActiveSelection(window.getSelection?.()),
      });
      touchState = step.state;
      if (step.state.mode === 'drag') {
        if (e.cancelable) e.preventDefault();
        applyDragFrame(step.offset);
      }
    };

    const finishTouch = (e: TouchEvent, cancelled: boolean): void => {
      if (!touchState || touchId === null) return;
      const cur = touchState;
      const changed = Array.from(e.changedTouches).find((item) => item.identifier === touchId);
      const endY: number = changed ? changed.clientY : lastTouchY;
      touchState = null;
      touchId = null;
      if (cur.mode !== 'drag') return;
      settleDrag(!cancelled && sheetDragClose(endY - cur.lockY, e.timeStamp - cur.lockAt));
    };
    const onTouchEnd = (e: TouchEvent): void => finishTouch(e, false);
    const onTouchCancel = (e: TouchEvent): void => finishTouch(e, true);

    const onPointerDown = (e: PointerEvent): void => {
      if (e.pointerType === 'touch' || (e.pointerType === 'mouse' && e.button !== 0)) return;
      if (e.target instanceof Element && e.target.closest(POINTER_SKIP_SEL)) return;
      const next = beginSheetBodyDrag({
        x: e.clientX,
        y: e.clientY,
        at: e.timeStamp,
        atTop: allScrollAncestorsAtTop(e.target, bodyEl),
        selecting: hasActiveSelection(window.getSelection?.()),
      });
      pointerState = next;
      activePointerId = next ? e.pointerId : null;
      lastPointerY = e.clientY;
    };

    const onPointerMove = (e: PointerEvent): void => {
      if (!pointerState || activePointerId !== e.pointerId) return;
      lastPointerY = e.clientY;
      const step = moveSheetBodyDrag(pointerState, {
        x: e.clientX,
        y: e.clientY,
        at: e.timeStamp,
        atTop: allScrollAncestorsAtTop(e.target, bodyEl),
        selecting: hasActiveSelection(window.getSelection?.()),
      });
      pointerState = step.state;
      if (step.state.mode === 'drag') {
        e.preventDefault();
        applyDragFrame(step.offset);
      }
    };

    const finishPointer = (e: PointerEvent, cancelled: boolean): void => {
      if (!pointerState || activePointerId !== e.pointerId) return;
      const cur = pointerState;
      const endY: number = Number.isFinite(e.clientY) ? e.clientY : lastPointerY;
      pointerState = null;
      activePointerId = null;
      if (cur.mode !== 'drag') return;
      settleDrag(!cancelled && sheetDragClose(endY - cur.lockY, e.timeStamp - cur.lockAt));
    };
    const onPointerUp = (e: PointerEvent): void => finishPointer(e, false);
    const onPointerCancel = (e: PointerEvent): void => finishPointer(e, true);

    bodyEl.addEventListener('touchstart', onTouchStart, { passive: true });
    bodyEl.addEventListener('touchmove', onTouchMove, { passive: false });
    bodyEl.addEventListener('touchend', onTouchEnd, { passive: true });
    bodyEl.addEventListener('touchcancel', onTouchCancel, { passive: true });
    bodyEl.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerCancel);
    return () => {
      bodyEl.removeEventListener('touchstart', onTouchStart);
      bodyEl.removeEventListener('touchmove', onTouchMove);
      bodyEl.removeEventListener('touchend', onTouchEnd);
      bodyEl.removeEventListener('touchcancel', onTouchCancel);
      bodyEl.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerCancel);
      clearSpring();
    };
  }, [open]);

  if (!open || typeof document === 'undefined') return null;
  const host: Element = document.querySelector('.cv') ?? document.body;
  const down = (e: React.PointerEvent<HTMLElement>): void => {
    if ((e.target as Element).closest('button')) return;
    drag.current = { y: e.clientY, at: e.timeStamp, id: e.pointerId };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const move = (e: React.PointerEvent<HTMLElement>): void => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId || !ref.current) return;
    applyDragFrame(sheetDragOffset(e.clientY - d.y));
  };
  const up = (e: React.PointerEvent<HTMLElement>): void => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    drag.current = null;
    const cancelled: boolean = e.type === 'pointercancel';
    settleDrag(!cancelled && sheetDragClose(e.clientY - d.y, e.timeStamp - d.at));
  };
  const grip = { onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: up };
  return createPortal(
    <>
      <div
        ref={scrimRef}
        className={`m-scrim${entered ? ' is-entered' : ''}${scrimClassName ? ` ${scrimClassName}` : ''}`}
        data-entered={entered ? '1' : undefined}
        aria-hidden="true"
        onClick={onClose}
      />
      <div
        ref={ref}
        className={`m-sheet${entered ? ' is-entered' : ''}${className ? ` ${className}` : ''}`}
        data-entered={entered ? '1' : undefined}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        tabIndex={-1}
      >
        <div className="m-sheet-grip" aria-hidden="true" {...grip} />
        {done ? (
          <div className="m-sheet-bar" {...grip}>
            <button type="button" className="m-sheet-x" onClick={onClose}>取消</button>
            <h2 id={titleId}>{title}</h2>
            <button type="button" className="m-sheet-done" onClick={done.onClick} disabled={done.disabled}>{done.label ?? '确定'}</button>
          </div>
        ) : title ? (
          <h2 className="m-sheet-title" id={titleId} {...grip}>{title}</h2>
        ) : null}
        <div ref={bodyRef} className="m-sheet-body">{children}</div>
        {foot ? (
          <div className="m-sheet-foot">
            <button type="button" className="btn pri" onClick={foot.primary.onClick} disabled={foot.primary.disabled}>{foot.primary.label ?? '确定'}</button>
            <button type="button" className="btn" onClick={onClose}>{foot.cancel ?? '取消'}</button>
          </div>
        ) : null}
      </div>
    </>,
    host,
  );
};
