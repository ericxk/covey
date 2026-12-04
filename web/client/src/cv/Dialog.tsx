/** 居中的弹层（负责人资料、讨论组的新建和管理共用）：挂在工作台根节点上（深浅色的变量跟着走），遮罩加模糊，Esc 或点遮罩关，
 *  打开时焦点进第一个能填的地方、关掉还给打开它的按钮。手机上占满全屏（docs/ui.md 2.5 弹层）。 */
import React, { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import './dialog.css';

export const Dialog: React.FC<{
  title: string;
  /** 标题下一行灰字：这个弹层是做什么的 */
  sub?: React.ReactNode;
  onClose: () => void;
  /** 底部：左边一句提示或错误，右边按钮 */
  foot: React.ReactNode;
  children: React.ReactNode;
  testid?: string;
  /** 正在发、等回执：遮罩和 Esc 不关（关了回执就没处说了） */
  busy?: boolean;
}> = ({ title, sub, onClose, foot, children, testid, busy = false }) => {
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef<() => void>(onClose);
  close.current = busy ? () => undefined : onClose;
  useEffect(() => {
    const back: Element | null = document.activeElement;
    const first: HTMLElement | null | undefined = panel.current?.querySelector<HTMLElement>('input:not([type=checkbox]):not([type=radio]), textarea, button.dg-first');
    (first ?? panel.current)?.focus();
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        close.current();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      if (back instanceof HTMLElement) back.focus();
    };
  }, []);
  const ui = (
    <div className="dg-mask" role="presentation" onMouseDown={(e: React.MouseEvent) => { if (e.target === e.currentTarget) close.current(); }}>
      <div className="dg" role="dialog" aria-modal="true" aria-label={title} ref={panel} tabIndex={-1} data-testid={testid}>
        <div className="dg-h">
          <div className="dg-ht">
            <h3>{title}</h3>
            {sub ? <p>{sub}</p> : null}
          </div>
          <button type="button" className="dg-x" aria-label="关闭" title="关闭（Esc）" onClick={() => close.current()} disabled={busy}><X /></button>
        </div>
        <div className="dg-b">{children}</div>
        <div className="dg-f">{foot}</div>
      </div>
    </div>
  );
  return createPortal(ui, document.querySelector('.cv') ?? document.body);
};

/** 一项表单：标签、计数、下面一行说明或错误 */
export const Field: React.FC<{
  label: string;
  htmlFor?: string;
  count?: { n: number; max: number };
  hint?: React.ReactNode;
  error?: string;
  children: React.ReactNode;
  optional?: boolean;
}> = ({ label, htmlFor, count, hint, error, children, optional }) => (
  <div className={`dg-fl${error ? ' bad' : ''}`}>
    <div className="dg-fh">
      <label htmlFor={htmlFor}>{label}{optional ? <span className="dg-opt">选填</span> : null}</label>
      {count ? <span className={`dg-len${count.n > count.max ? ' over' : ''}`}>{count.n}/{count.max}</span> : null}
    </div>
    {children}
    {error ? <p className="dg-err" role="alert">{error}</p> : hint ? <p className="dg-hint">{hint}</p> : null}
  </div>
);

/** 字数（按字算，emoji 算一个） */
export const charCount = (s: string): number => Array.from(s.trim()).length;
