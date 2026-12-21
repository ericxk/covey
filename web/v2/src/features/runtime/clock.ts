/**
 * 全局共享 1 秒叶级时钟：
 * 仅在存在活跃运行项订阅时启动单一定时器，订阅归零立即 clearInterval，避免 0 运行空转与整页重绘；
 * 空闲重启首帧返回最新秒数且 active === false 时快照稳定不跨秒撕裂。
 */
import * as React from 'react';

const listeners = new Set<() => void>();
let currentSec = Math.floor(Date.now() / 1000);
let timerId: number | null = null;

function ensureStarted(): void {
  if (timerId !== null || typeof window === 'undefined') return;
  const fresh = Math.floor(Date.now() / 1000);
  const changed = fresh !== currentSec;
  currentSec = fresh;
  timerId = window.setInterval(() => {
    currentSec = Math.floor(Date.now() / 1000);
    for (const fn of listeners) {
      fn();
    }
  }, 1000);
  if (changed) {
    for (const fn of listeners) {
      fn();
    }
  }
}

function stopIfIdle(): void {
  if (listeners.size > 0 || timerId === null || typeof window === 'undefined') return;
  window.clearInterval(timerId);
  timerId = null;
}

function subscribeClock(listener: () => void): () => void {
  listeners.add(listener);
  ensureStarted();
  return () => {
    listeners.delete(listener);
    stopIfIdle();
  };
}

function subscribeNoop(): () => void {
  return () => undefined;
}

/** 仅在 active === true 时订阅共享 1 秒时钟；active === false 时零定时器、零重绘且快照稳定。 */
export function useSharedSecondClock(active: boolean): number {
  const anchorSec = React.useMemo(() => Math.floor(Date.now() / 1000), [active]);
  const subscribe = active ? subscribeClock : subscribeNoop;
  const getSnap = React.useCallback(
    () => (active ? (timerId !== null ? currentSec : anchorSec) : anchorSec),
    [active, anchorSec],
  );
  return React.useSyncExternalStore(subscribe, getSnap, getSnap);
}
