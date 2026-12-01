/* 点下就有反馈（T1081 navIntentStore）：侧栏、底栏的导航在 pointerdown 时先记下“要去哪”，被点的那一项当场高亮、主栏顶上亮一条细进度条，
 * 不等新页面渲染完（以前高亮读的是路由的位置，要等新页面整页画完才变，点了像没点）。到了（路由的位置对上了）、
 * 手指滑走（pointercancel，是在滚动）、按下后迟迟没有点击，都清掉。 */
import { create } from 'zustand';

export interface NavIntent {
  /** 要去的路径（不带查询串）；null 是没有 */
  to: string | null;
  /** down：按下了还没松开（可能是要滚动）；go：点了，等新页面 */
  phase: 'down' | 'go' | null;
  at: number;
}

export const useNavIntentStore = create<NavIntent>(() => ({ to: null, phase: null, at: 0 }));

/** 按下多久没变成点击就当没点（手指按住在滚） */
export const DOWN_EXPIRE_MS = 900;
/** 点了以后最多等多久（新页面再慢也不一直挂着进度条） */
export const GO_EXPIRE_MS = 5000;

let timer = 0;
const listeners = new Set<(to: string) => void>();

function arm(ms: number): void {
  if (typeof window === 'undefined') return;
  if (timer) window.clearTimeout(timer);
  timer = window.setTimeout(() => {
    timer = 0;
    clearIntent();
  }, ms);
}

/** 只认路径部分 */
export const pathOf = (to: string): string => to.split(/[?#]/u)[0] || '/';

/** 按下了一个导航（还没松开） */
export function intendDown(to: string): void {
  const p: string = pathOf(to);
  useNavIntentStore.setState({ to: p, phase: 'down', at: Date.now() });
  arm(DOWN_EXPIRE_MS);
}

/** 点了一个导航：通知想知道的人（预取让路） */
export function intendGo(to: string): void {
  const p: string = pathOf(to);
  useNavIntentStore.setState({ to: p, phase: 'go', at: Date.now() });
  arm(GO_EXPIRE_MS);
  listeners.forEach((l: (to: string) => void) => l(p));
}

export function clearIntent(): void {
  if (timer && typeof window !== 'undefined') window.clearTimeout(timer);
  timer = 0;
  if (useNavIntentStore.getState().to !== null) useNavIntentStore.setState({ to: null, phase: null, at: 0 });
}

/** 路由的位置变了：到了要去的地方（或去了别处）就清掉 */
export function settleIntent(pathname: string): void {
  const s: NavIntent = useNavIntentStore.getState();
  if (s.to === null) return;
  if (s.phase === 'go' || s.to === pathname) clearIntent();
}

/** 有人点了导航（预取队列用它取消排着的） */
export function onIntent(l: (to: string) => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

/**
 * 一个导航项现在算不算“在这”：有去向时只看去向（被点的那项马上亮、原来那项马上灭），没有就看路由的位置。
 * match 判断一个路径是不是这一项
 */
export function useNavOn(match: (path: string) => boolean, pathname: string): boolean {
  return useNavIntentStore((s: NavIntent) => (s.to !== null ? match(s.to) : match(pathname)));
}

/** 导航链接要挂的几个事件：按下记去向，点了确认，手指滑走（在滚）清掉 */
export function intentProps(to: string): {
  onPointerDown: (e: { button?: number; pointerType?: string }) => void;
  onPointerCancel: () => void;
  onClick: (e: { defaultPrevented?: boolean; metaKey?: boolean; ctrlKey?: boolean; shiftKey?: boolean; altKey?: boolean; button?: number }) => void;
} {
  return {
    onPointerDown: (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      intendDown(to);
    },
    onPointerCancel: () => clearIntent(),
    onClick: (e) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || (e.button !== undefined && e.button !== 0)) {
        clearIntent();
        return;
      }
      intendGo(to);
    },
  };
}

/** 不是链接、点了用 navigate 跳的按钮（看板卡片上的“去回答”“打开话题”）：按下就记去向（高亮、进度条），点了照旧跳 */
export function intentButton(to: string, go: () => void): {
  onPointerDown: (e: { button?: number }) => void;
  onPointerCancel: () => void;
  onClick: () => void;
} {
  return {
    onPointerDown: (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      intendDown(to);
    },
    onPointerCancel: () => clearIntent(),
    onClick: () => {
      intendGo(to);
      go();
    },
  };
}
