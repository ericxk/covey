/**
 * v2 弹层共用工具（零外部业务模块耦合）：
 * 1. portalContainer：优先挂到 [data-v2-root]，脱离壳层或单测时退回 document.body；
 * 2. PaneActiveProvider / usePaneActive：供分屏或保活容器通知所在窗格失活并自动关闭打开中的弹层；
 * 3. RouteCloseGuard：在 React Router 内路由变化时自动关闭弹层，脱离 Router 静默跳过。
 */
import {
  createContext,
  createElement,
  useCallback,
  useContext,
  useEffect,
  useRef,
  type ReactElement,
  type ReactNode,
  type RefObject,
} from 'react';
import { useInRouterContext, useLocation } from 'react-router-dom';

const PaneActiveContext = createContext<boolean>(true);

export function PaneActiveProvider({
  active,
  children,
}: {
  active: boolean;
  children: ReactNode;
}): ReactElement {
  return createElement(PaneActiveContext.Provider, { value: active }, children);
}

export function usePaneActive(): boolean {
  return useContext(PaneActiveContext);
}

export const portalContainer: RefObject<HTMLElement | null> = Object.freeze({
  get current(): HTMLElement | null {
    if (typeof document === 'undefined') return null;
    return (
      document.querySelector<HTMLElement>('[data-v2-root]') ??
      document.getElementById('root') ??
      document.body
    );
  },
}) as RefObject<HTMLElement | null>;

export interface CloseActions {
  close: () => void;
}

export interface PaneCloseOptions<D, A extends CloseActions> {
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean, details: D) => void;
  actionsRef?: RefObject<A | null>;
}

export function usePaneClose<D, A extends CloseActions>({
  open,
  defaultOpen = false,
  onOpenChange,
  actionsRef,
}: PaneCloseOptions<D, A>): {
  onOpenChange: (open: boolean, details: D) => void;
  actionsRef: RefObject<A | null>;
} {
  const active: boolean = usePaneActive();
  const own = useRef<A | null>(null);
  const ref: RefObject<A | null> = actionsRef ?? own;
  const isOpen = useRef<boolean>(open ?? defaultOpen);
  if (open !== undefined) isOpen.current = open;
  const change = useCallback(
    (next: boolean, details: D): void => {
      isOpen.current = next;
      onOpenChange?.(next, details);
    },
    [onOpenChange],
  );
  useEffect(() => {
    if (!active && isOpen.current) ref.current?.close();
  }, [active, ref]);
  return { onOpenChange: change, actionsRef: ref };
}

function RouteCloseWatcher({ open, onClose }: { open: boolean; onClose: () => void }): null {
  const { pathname, search } = useLocation();
  const routeKey: string = `${pathname}${search}`;
  const openedAt = useRef<string | null>(null);
  const closeRef = useRef<() => void>(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) {
      openedAt.current = null;
      return;
    }
    if (openedAt.current === null) {
      openedAt.current = routeKey;
      return;
    }
    if (openedAt.current !== routeKey) {
      openedAt.current = routeKey;
      closeRef.current();
    }
  }, [open, routeKey]);
  return null;
}

export function RouteCloseGuard({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}): ReactElement | null {
  const inRouter: boolean = useInRouterContext();
  if (!inRouter || !open) return null;
  return createElement(RouteCloseWatcher, { open, onClose });
}
