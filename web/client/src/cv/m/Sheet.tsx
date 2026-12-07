/** 手机的底部弹层（手机端重构第 2 批，cv/m/ 原语之一）：全站从下面升起来的面板都用它（成员列表、换配置、选模型、用量日历、
 * 工作空间、分享……各批换过来）。
 *
 * - 后面一层遮罩，点遮罩、按 Esc、按住顶上的把手往下拖（gesture.ts 的 sheetDragClose）都关；
 * - 最高到可视区往下 48px（键盘开着时按 --app-h 算，不落到键盘后面）；里面自己竖着滚，滚到头不带着下面的页面；
 * - 底部只让出 Home 条（--sa-b），不为右下角的平台浮标抬高。主确认键放在浮标盖不到的地方，二选一：
 *   1. done：顶栏右上「完成」（左边「取消」、中间标题），iOS 的做法；
 *   2. foot：底部一行，主按钮贴左、「取消」紧跟在它右边，右边空着（实测浮标没点掉时两个按钮都 0% 被挡，比通栏矮 52px）。
 *   不给主按钮放在右下角的写法。
 * 挂在 .cv 下面（读得到主题颜色和令牌），不在页面里面（页面切换的动画会带着 fixed 的东西一起动）。样式在 primitives.css 的 Sheet 一节。 */
import React, { useEffect, useId, useRef } from 'react';
import { createPortal } from 'react-dom';
import { sheetDragClose } from './gesture';
import { useBackgroundInert } from '../bgInert';

interface Act {
  label?: string;
  onClick: () => void;
  disabled?: boolean;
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
  children: React.ReactNode;
}> = ({ open, onClose, title, done, foot, className, scrimClassName, children }) => {
  const ref = useRef<HTMLDivElement | null>(null);
  const titleId: string = useId();
  // 按下把手的位置和时刻：松手时按拖了多远、多快决定关不关
  const drag = useRef<{ y: number; at: number; id: number } | null>(null);
  const closeRef = useRef<() => void>(onClose);
  closeRef.current = onClose;
  useBackgroundInert(open);
  // 关的时候还给打开前聚焦的那个（按钮、输入框）；若抽屉内动作已显式把焦点移到外部目标（如输入框），不再抢回；
  // onClose 走 ref，外层重渲染不重跑聚焦，避免抢走弹层内输入框焦点
  useEffect(() => {
    if (!open) return undefined;
    const back: Element | null = document.activeElement;
    const sheetEl: HTMLDivElement | null = ref.current;
    ref.current?.focus({ preventScroll: true });
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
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
    ref.current.style.transform = `translate3d(0,${Math.max(0, e.clientY - d.y)}px,0)`;
  };
  const up = (e: React.PointerEvent<HTMLElement>): void => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    drag.current = null;
    if (ref.current) ref.current.style.transform = '';
    if (sheetDragClose(e.clientY - d.y, e.timeStamp - d.at)) onClose();
  };
  const grip = { onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: up };
  return createPortal(
    <>
      <div className={`m-scrim${scrimClassName ? ` ${scrimClassName}` : ''}`} aria-hidden="true" onClick={onClose} />
      <div
        ref={ref}
        className={`m-sheet${className ? ` ${className}` : ''}`}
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
        <div className="m-sheet-body">{children}</div>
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
