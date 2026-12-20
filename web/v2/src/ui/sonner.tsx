/**
 * v2 统一通知条（零业务 store 耦合）：
 * 支持显式传 theme，缺省自动跟随 html[data-theme]；桌面端居中浮底，手机端让出顶部安全区。
 */
import * as React from 'react';
import {
  CircleAlert,
  CircleCheck,
  CircleX,
  Info,
  Loader2,
  X,
} from 'lucide-react';
import { Toaster as Sonner, type ToasterProps } from 'sonner';
import { cn } from './cn';
import './toast.css';

function useIsDesktop(): boolean {
  const [desktop, setDesktop] = React.useState<boolean>(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(min-width: 768px)').matches
      : true,
  );
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(min-width: 768px)');
    const onChange = (): void => setDesktop(mq.matches);
    onChange();
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  return desktop;
}

function useDocumentTheme(): 'light' | 'dark' {
  const [theme, setTheme] = React.useState<'light' | 'dark'>(() => {
    if (typeof document === 'undefined') return 'light';
    return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
  });
  React.useEffect(() => {
    if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') return undefined;
    const root = document.documentElement;
    const sync = (): void => setTheme(root.dataset.theme === 'dark' ? 'dark' : 'light');
    const obs = new MutationObserver(sync);
    obs.observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    return () => obs.disconnect();
  }, []);
  return theme;
}

const Toaster = React.memo(function Toaster({
  className,
  style,
  icons,
  theme,
  position,
  offset,
  mobileOffset,
  ...props
}: ToasterProps): React.ReactElement {
  const desktop = useIsDesktop();
  const docTheme = useDocumentTheme();
  const resolvedTheme: ToasterProps['theme'] = theme ?? docTheme;
  const resolvedPosition: ToasterProps['position'] =
    position ?? (desktop ? 'bottom-center' : 'top-center');
  const resolvedOffset: ToasterProps['offset'] =
    offset ??
    (desktop ? { top: 56, bottom: 24 } : { top: 'calc(var(--v2-sa-t, env(safe-area-inset-top, 0px)) + 8px)' });
  const resolvedMobileOffset: ToasterProps['mobileOffset'] =
    mobileOffset ?? {
      top: 'calc(var(--v2-sa-t, env(safe-area-inset-top, 0px)) + 8px)',
      left: 12,
      right: 12,
    };

  return (
    <Sonner
      dir="ltr"
      theme={resolvedTheme}
      className={cn('toaster v2-toaster group', className)}
      position={resolvedPosition}
      offset={resolvedOffset}
      mobileOffset={resolvedMobileOffset}
      icons={{
        success: <CircleCheck className="size-4" style={{ color: 'var(--v2-ok)' }} />,
        info: <Info className="size-4" style={{ color: 'var(--v2-accent)' }} />,
        warning: <CircleAlert className="size-4" style={{ color: 'var(--v2-warn)' }} />,
        error: <CircleX className="size-4" style={{ color: 'var(--v2-err)' }} />,
        close: <X className="size-4" style={{ color: 'var(--v2-ink-3)' }} />,
        loading: <Loader2 className="size-4 animate-spin" style={{ color: 'var(--v2-accent)' }} />,
        ...icons,
      }}
      style={
        {
          '--normal-bg': 'var(--v2-surface)',
          '--normal-text': 'var(--v2-ink)',
          '--normal-border': 'var(--v2-line-strong)',
          '--border-radius': 'var(--v2-r-card)',
          ...style,
        } as React.CSSProperties
      }
      {...props}
    />
  );
});

export { Toaster };
