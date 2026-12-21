/**
 * 全局共享 1 秒叶级时钟：
 * 仅在存在活跃运行项订阅时启动单一定时器，订阅归零立即 clearInterval，避免 0 运行空转与整页重绘。
 */
import * as React from 'react';

const listeners = new Set<() => void>();
let currentSec = Math.floor(Date.now() / 1000);
let timerId: number | null = null;

function ensureStarted(): void {
  if (timerId !== null || typeof window === 'undefined') return;
  currentSec = Math.floor(Date.now() / 1000);
  timerId = window.setInterval(() => {
    currentSec = Math.floor(Date.now() / 1000);
    for (const fn of listeners) {
      fn();
    }
  }, 1000);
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

function getClockSnapshot(): number {
  return currentSec;
}

/** 仅在 active === true 时订阅共享 1 秒时钟；active === false 时零定时器、零重绘。 */
export function useSharedSecondClock(active: boolean): number {
  const subscribe = active ? subscribeClock : subscribeNoop;
  const getSnap = React.useCallback(
    () => (active ? getClockSnapshot() : Math.floor(Date.now() / 1000)),
    [active],
  );
  return React.useSyncExternalStore(subscribe, getSnap, getSnap);
}
