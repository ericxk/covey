/**
 * 动效原语：GlideMenu、Fold、Stagger、useAutoFold、SlideSwap、Odometer。
 */
import * as React from 'react';
import { cn } from './cn';
import {
  AUTO_FOLD_MS,
  glideOffset,
  odometerParts,
  prefersReducedMotion,
  slideDirection,
} from './logic';
import './ui.css';

export interface GlideMenuProps extends React.ComponentProps<'div'> {
  markClassName?: string;
}

interface GlideBox {
  y: number;
  h: number;
  on: boolean;
  jump: boolean;
}

export function GlideMenu({
  className,
  markClassName,
  children,
  onPointerOver,
  onPointerLeave,
  onFocus,
  onBlur,
  ...props
}: GlideMenuProps): React.ReactElement {
  const box = React.useRef<HTMLDivElement | null>(null);
  const [mark, setMark] = React.useState<GlideBox>({ y: 0, h: 0, on: false, jump: true });
  const atRow = React.useRef<HTMLElement | null>(null);

  const moveTo = (target: EventTarget | null): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !(target instanceof Element)) return;
    const row: HTMLElement | null = target.closest<HTMLElement>('[data-glide-row]');
    if (
      !row ||
      row === atRow.current ||
      !el.contains(row) ||
      row.matches('[data-disabled],[aria-disabled="true"]')
    ) {
      return;
    }
    atRow.current = row;
    const top: number = glideOffset(
      row.getBoundingClientRect().top,
      el.getBoundingClientRect().top,
      el.scrollTop,
    );
    const h: number = row.offsetHeight;
    setMark((was) =>
      was.on && was.y === top && was.h === h ? was : { y: top, h, on: true, jump: !was.on },
    );
  };

  const isKeyboardFocused = (node: EventTarget | null): boolean => {
    if (!(node instanceof Element)) return false;
    try {
      return node.matches(':focus-visible');
    } catch {
      return false;
    }
  };

  const hide = (): void => {
    atRow.current = null;
    setMark((was) => (was.on ? { ...was, on: false } : was));
  };

  React.useEffect(() => {
    atRow.current = null;
  }, [children]);

  React.useEffect(() => {
    if (!mark.jump || !mark.on) return undefined;
    const id: number = requestAnimationFrame(() => setMark((was) => ({ ...was, jump: false })));
    return () => cancelAnimationFrame(id);
  }, [mark.jump, mark.on]);

  return (
    <div
      ref={box}
      className={cn('v2-glide', className)}
      onPointerOver={(e) => {
        moveTo(e.target);
        onPointerOver?.(e);
      }}
      onPointerLeave={(e) => {
        const ae: Element | null = typeof document !== 'undefined' ? document.activeElement : null;
        if (!ae || !box.current?.contains(ae) || !isKeyboardFocused(ae)) hide();
        onPointerLeave?.(e);
      }}
      onFocus={(e) => {
        if (isKeyboardFocused(e.target)) moveTo(e.target);
        onFocus?.(e);
      }}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node | null)) hide();
        onBlur?.(e);
      }}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn('v2-glide-mark', markClassName)}
        data-on={mark.on ? '' : undefined}
        data-jump={mark.jump ? '' : undefined}
        style={{ '--glide-y': `${mark.y}px`, '--glide-h': `${mark.h}px` } as React.CSSProperties}
      />
      {children}
    </div>
  );
}

export interface FoldProps extends React.ComponentProps<'div'> {
  open: boolean;
  rail?: boolean;
}

export function Fold({
  open,
  rail,
  className,
  children,
  ...props
}: FoldProps): React.ReactElement {
  return (
    <div
      className="v2-fold"
      data-open={open ? '' : undefined}
      {...(open ? {} : { inert: true, 'aria-hidden': true })}
    >
      <div className="v2-fold-inner">
        <div className={cn(rail && 'v2-fold-rail', className)} {...props}>
          {children}
        </div>
      </div>
    </div>
  );
}

export function Stagger({
  className,
  children,
  ...props
}: React.ComponentProps<'div'>): React.ReactElement {
  return (
    <div className={cn('v2-stagger', className)} {...props}>
      {React.Children.map(children, (child, i) =>
        React.isValidElement<{ style?: React.CSSProperties }>(child)
          ? React.cloneElement(child, {
              style: { ...child.props.style, '--i': i } as React.CSSProperties,
            })
          : child,
      )}
    </div>
  );
}

export function useAutoFold(running: boolean): {
  open: boolean;
  toggle: () => void;
  manual: boolean;
} {
  const [open, setOpen] = React.useState<boolean>(running);
  const [manual, setManual] = React.useState<boolean>(false);
  React.useEffect(() => {
    if (manual) return undefined;
    if (running) {
      setOpen(true);
      return undefined;
    }
    const id: ReturnType<typeof setTimeout> = setTimeout(() => setOpen(false), AUTO_FOLD_MS);
    return () => clearTimeout(id);
  }, [running, manual]);
  const toggle = React.useCallback((): void => {
    setManual(true);
    setOpen((was) => !was);
  }, []);
  return { open, toggle, manual };
}

export interface SlideSwapProps {
  index: number;
  children: React.ReactNode;
  className?: string;
}

interface Pane {
  index: number;
  node: React.ReactNode;
  dir: 'up' | 'down';
}

export function SlideSwap({ index, children, className }: SlideSwapProps): React.ReactElement {
  const current = React.useRef<HTMLDivElement | null>(null);
  const last = React.useRef<{ index: number; node: React.ReactNode }>({ index, node: children });
  const prevHeight = React.useRef<number | null>(null);
  const [leaving, setLeaving] = React.useState<Pane | null>(null);
  const [height, setHeight] = React.useState<number | null>(null);

  React.useLayoutEffect(() => {
    const prev = last.current;
    if (prev.index !== index) {
      const reduce: boolean = prefersReducedMotion();
      if (!reduce) {
        setLeaving({ ...prev, dir: slideDirection(prev.index, index) });
        if (prevHeight.current !== null) setHeight(prevHeight.current);
      } else {
        setLeaving(null);
        setHeight(null);
      }
    }
    last.current = { index, node: children };
    const el: HTMLDivElement | null = current.current;
    if (el && prev.index === index) prevHeight.current = el.offsetHeight;
  }, [children, index]);

  React.useLayoutEffect(() => {
    if (!leaving) {
      setHeight(null);
      const el: HTMLDivElement | null = current.current;
      if (el) prevHeight.current = el.offsetHeight;
      return undefined;
    }
    const el: HTMLDivElement | null = current.current;
    if (!el) return undefined;
    const raf: number = window.requestAnimationFrame(() => {
      if (current.current) setHeight(current.current.offsetHeight);
    });
    if (typeof ResizeObserver === 'undefined') return () => window.cancelAnimationFrame(raf);
    const watch = new ResizeObserver(() => setHeight(el.offsetHeight));
    watch.observe(el);
    return () => {
      window.cancelAnimationFrame(raf);
      watch.disconnect();
    };
  }, [index, leaving]);

  React.useEffect(() => {
    if (!leaving) return undefined;
    const id: ReturnType<typeof setTimeout> = setTimeout(() => {
      setLeaving(null);
      setHeight(null);
    }, 340);
    return () => clearTimeout(id);
  }, [leaving]);

  const animating: boolean = Boolean(leaving);
  return (
    <div
      className={cn('v2-slide', className)}
      data-animating={animating ? '1' : undefined}
      style={animating && height !== null ? { height } : undefined}
    >
      {leaving ? (
        <div
          key={`leave-${leaving.index}`}
          className="v2-slide-pane"
          data-leave={leaving.dir}
          aria-hidden="true"
          inert
        >
          {leaving.node}
        </div>
      ) : null}
      <div
        key={`pane-${index}`}
        ref={current}
        className="v2-slide-pane"
        data-enter={leaving ? leaving.dir : undefined}
      >
        {children}
      </div>
    </div>
  );
}

const DIGITS: readonly string[] = ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9'];

export function Odometer({
  value,
  className,
}: {
  value: number | string;
  className?: string;
}): React.ReactElement {
  const text: string = String(value);
  return (
    <span className={cn('v2-odometer', className)} aria-label={text} role="img">
      {odometerParts(value).map((part, i) =>
        'digit' in part ? (
          <span key={`${text.length}-${i}`} className="v2-odometer-digit" aria-hidden="true">
            <span
              className="v2-odometer-strip"
              style={{ '--d': part.digit } as React.CSSProperties}
            >
              {DIGITS.map((d) => (
                <span key={d}>{d}</span>
              ))}
            </span>
          </span>
        ) : (
          <span key={`${text.length}-${i}`} aria-hidden="true">
            {part.text}
          </span>
        ),
      )}
    </span>
  );
}
