import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { usePaneFocused } from './PaneContext';
import {
  activeIndex,
  cardTop,
  gap,
  isPointInsideRect,
  JUMP_RAIL_HOVER_DELAY_MS,
  pickIndex,
  resolveMarkTops,
  shouldShowJumpRail,
  tickLength,
  type Mark,
} from './jumpMarks';
import './jumprail.css';

/** 刻度区上下留的空：底下躲开「回到最新」 */
const PAD_TOP = 16;
const PAD_BOTTOM = 56;

/**
 * 对话区左边的刻度导航：一句你说的话（话题页是一轮）一条刻度，眼前这条最长；
 * 鼠标停留在刻度上（经短暂悬停意图延迟，避免横穿分屏边界误弹挡字）出预览卡，点一下跳过去并立即收起。
 * 离开刻度区、滚动对话、点击跳转、失焦切屏或窗格变窄均立刻收起预览卡，杜绝气泡粘住不消失。
 */
export const JumpRail: React.FC<{
  marks: Mark[];
  feed: React.RefObject<HTMLDivElement | null>;
  onJump: (seq: number, topicKey?: string) => void;
}> = ({ marks, feed, onJump }) => {
  const paneActive: boolean = usePaneActive();
  const paneFocused: boolean = usePaneFocused();
  const [boxH, setBoxH] = useState<number>(0);
  const [canShow, setCanShow] = useState<boolean>(false);
  const [active, setActive] = useState<number>(marks.length - 1);
  const [hover, setHover] = useState<number | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const [cardH, setCardH] = useState<number>(96);
  /** 鼠标进刻度区那刻的位置和间距：在里面时不跟着新来的一轮、输入框变高重新居中 */
  const [held, setHeld] = useState<{ top: number; g: number } | null>(null);
  const navRef = useRef<HTMLElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const btns = useRef<(HTMLButtonElement | null)[]>([]);
  const hoverTimerRef = useRef<number>(0);
  const pendingHoverRef = useRef<{ index: number; held: { top: number; g: number } } | null>(null);
  const seqKey: string = marks.map((m: Mark) => `${m.topicKey ?? ''}:${m.seq}`).join(',');

  const cancelHoverTimer = useCallback((): void => {
    if (hoverTimerRef.current) {
      window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = 0;
    }
    pendingHoverRef.current = null;
  }, []);

  const clearPreview = useCallback((): void => {
    cancelHoverTimer();
    setHover(null);
    setFocus(null);
    setHeld(null);
  }, [cancelHoverTimer]);

  // 眼前这条：滚动时（每帧最多一次）和内容变了时重算；对话一滚动立即收起悬停预览避免压字或残留
  useEffect(() => {
    const el: HTMLDivElement | null = feed.current;
    if (!el) return;
    let raf = 0;
    const measure = (): void => {
      raf = 0;
      const base: number = el.getBoundingClientRect().top - el.scrollTop;
      const nodes: { seq: number; topicKey?: string; top: number }[] = [];
      el.querySelectorAll<HTMLElement>('[data-seq]').forEach((x: HTMLElement) => {
        nodes.push({ seq: Number(x.dataset.seq), topicKey: x.dataset.topicKey, top: x.getBoundingClientRect().top - base });
      });
      const tops: (number | null)[] = resolveMarkTops(marks, nodes);
      setActive(activeIndex(tops, { top: el.scrollTop, client: el.clientHeight, height: el.scrollHeight }));
      setBoxH(el.clientHeight);
      setCanShow(shouldShowJumpRail(marks.length, { scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, clientWidth: el.clientWidth }));
    };
    const later = (): void => {
      if (!raf) raf = window.requestAnimationFrame(measure);
    };
    const onFeedScroll = (): void => {
      clearPreview();
      later();
    };
    measure();
    el.addEventListener('scroll', onFeedScroll, { passive: true });
    el.addEventListener('wheel', clearPreview, { passive: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(later);
    ro?.observe(el);
    if (el.firstElementChild) ro?.observe(el.firstElementChild);
    return () => {
      el.removeEventListener('scroll', onFeedScroll);
      el.removeEventListener('wheel', clearPreview);
      ro?.disconnect();
      if (raf) window.cancelAnimationFrame(raf);
    };
  }, [feed, seqKey, marks, clearPreview]);

  useEffect(() => () => cancelHoverTimer(), [cancelHoverTimer]);

  // 窗格隐藏、失焦、变窄不可显示或刻度列表缩减时立即清零，防止重新显现时带出旧预览卡
  useEffect(() => {
    if (!paneActive || !paneFocused || !canShow || marks.length < 2) {
      clearPreview();
    }
  }, [paneActive, paneFocused, canShow, marks.length, clearPreview]);

  useEffect(() => {
    if (hover !== null && hover >= marks.length) clearPreview();
  }, [hover, marks.length, clearPreview]);

  const shown: number | null = hover ?? focus;
  const trackingPointer: boolean = hover !== null || focus !== null;

  // 预览态兜底守卫：窗口失焦、切标签、按 Esc 或浏览器漏发 pointerleave 时立即收起
  useEffect(() => {
    if (!trackingPointer) return undefined;
    const onBlur = (): void => clearPreview();
    const onVisibility = (): void => {
      if (document.visibilityState === 'hidden') clearPreview();
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') clearPreview();
    };
    const onWinPointerMove = (e: PointerEvent): void => {
      if (e.pointerType === 'touch') return;
      const nav: HTMLElement | null = navRef.current;
      if (!nav) {
        clearPreview();
        return;
      }
      if (!isPointInsideRect(e.clientX, e.clientY, nav.getBoundingClientRect(), 2)) {
        clearPreview();
      }
    };
    window.addEventListener('blur', onBlur);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('pointermove', onWinPointerMove, { passive: true });
    return () => {
      window.removeEventListener('blur', onBlur);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pointermove', onWinPointerMove);
    };
  }, [trackingPointer, clearPreview]);

  useLayoutEffect(() => {
    if (shown !== null && card.current) setCardH(card.current.offsetHeight);
  }, [shown]);

  if (marks.length < 2 || !boxH || !canShow) return null;
  const room: number = Math.max(0, boxH - PAD_TOP - PAD_BOTTOM);
  const liveG: number = gap(marks.length, room);
  const g: number = held ? held.g : liveG;
  const total: number = g * marks.length;
  const top: number = held ? held.top : Math.max(PAD_TOP, Math.round((boxH - PAD_BOTTOM + PAD_TOP - liveG * marks.length) / 2));
  const cur: number = Math.min(Math.max(active, 0), marks.length - 1);
  const m: Mark | undefined = shown === null ? undefined : marks[shown];

  const go = (i: number): void => {
    const x: Mark | undefined = marks[i];
    clearPreview();
    if (x) onJump(x.seq, x.topicKey);
  };
  const at = (e: React.PointerEvent | React.MouseEvent, prev: number | null): number =>
    pickIndex(e.clientY - e.currentTarget.getBoundingClientRect().top, g, marks.length, prev);
  const onMove = (e: React.PointerEvent<HTMLElement>): void => {
    if (e.pointerType === 'touch') return;
    const i: number = at(e, hover ?? pendingHoverRef.current?.index ?? null);
    if (hover !== null) {
      if (!held) setHeld({ top, g });
      if (i !== hover) setHover(i);
      return;
    }
    pendingHoverRef.current = { index: i, held: held ?? { top, g } };
    if (!hoverTimerRef.current) {
      hoverTimerRef.current = window.setTimeout(() => {
        hoverTimerRef.current = 0;
        const pending = pendingHoverRef.current;
        pendingHoverRef.current = null;
        if (!pending) return;
        setHeld(pending.held);
        setHover(pending.index);
      }, JUMP_RAIL_HOVER_DELAY_MS);
    }
  };
  const onLeave = (): void => {
    clearPreview();
  };
  // 鼠标点：跳到预览卡上那条（按下、松开跨了两条刻度时 click 落在 nav 上，也照样跳），跳完立刻收起预览卡；键盘回车、空格（detail 为 0）跳到有焦点的那条
  const onClick = (e: React.MouseEvent<HTMLElement>): void => {
    const own: string | undefined = (e.target as HTMLElement).closest<HTMLElement>('[data-i]')?.dataset.i;
    if (e.detail === 0) {
      if (own !== undefined) go(Number(own));
      return;
    }
    go(hover ?? pendingHoverRef.current?.index ?? at(e, null));
  };
  const onKey = (e: React.KeyboardEvent, i: number): void => {
    const to: number | null = e.key === 'ArrowUp' ? i - 1 : e.key === 'ArrowDown' ? i + 1 : e.key === 'Home' ? 0 : e.key === 'End' ? marks.length - 1 : null;
    if (to === null) return;
    e.preventDefault();
    btns.current[Math.max(0, Math.min(marks.length - 1, to))]?.focus();
  };

  return (
    <>
      <nav
        ref={navRef}
        className="jr"
        aria-label="按你说的话跳转"
        style={{ top, height: total }}
        onPointerEnter={onMove}
        onPointerMove={onMove}
        onPointerLeave={onLeave}
        onPointerCancel={onLeave}
        onClick={onClick}
      >
        {marks.map((x: Mark, i: number) => (
          <button
            type="button"
            key={`${x.topicKey ?? ''}:${x.seq}`}
            data-i={i}
            ref={(b: HTMLButtonElement | null) => { btns.current[i] = b; }}
            className={`jr-t${i === cur ? ' on' : ''}${i === shown ? ' hv' : ''}${x.quiet ? ' quiet' : ''}`}
            style={{ height: g }}
            tabIndex={i === cur ? 0 : -1}
            aria-label={`${x.meta}：${x.title}`}
            aria-current={i === cur ? 'location' : undefined}
            // 只有键盘移过来才出卡片：鼠标点完焦点留在刻度上，卡片不该一直盖着正文
            onFocus={(e: React.FocusEvent<HTMLButtonElement>) => setFocus(e.currentTarget.matches(':focus-visible') ? i : null)}
            onBlur={() => setFocus(null)}
            onKeyDown={(e: React.KeyboardEvent) => onKey(e, i)}
          >
            <i style={{ width: tickLength(i, cur, shown) }} />
          </button>
        ))}
      </nav>
      {m && shown !== null ? (
        <div className="jr-card" ref={card} aria-hidden="true" style={{ top: cardTop(top + shown * g + g / 2, cardH, boxH) }}>
          <div className="jr-h">
            <b>{m.title}</b>
            <span>{m.meta}</span>
          </div>
          {m.body ? <p>{m.body}</p> : null}
        </div>
      ) : null}
    </>
  );
};
