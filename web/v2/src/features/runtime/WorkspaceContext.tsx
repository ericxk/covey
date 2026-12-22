/**
 * 工作台业务上下文（FeatureWorkspaceProvider）：
 * - 持有稳定不变的 WorkspaceEngine 与 HubClient 引用；
 * - 提供按 scope 窄订阅（useWorkspaceScope）与停止防重入订阅（useIsStopping）。
 */
import * as React from 'react';
import type { HubClient } from '@v2/net';
import { useStore } from '@v2/store';
import { WorkspaceEngine } from './mockWorkspace';

interface WorkspaceContextValue {
  engine: WorkspaceEngine;
  hubClient: HubClient;
}

const WorkspaceContext = React.createContext<WorkspaceContextValue | null>(null);

export function FeatureWorkspaceProvider({
  hubClient,
  children,
}: {
  hubClient: HubClient;
  children: React.ReactNode;
}): React.ReactElement {
  const store = useStore();
  const engine = React.useMemo(
    () => new WorkspaceEngine(store, hubClient),
    [store, hubClient],
  );

  React.useEffect(() => {
    engine.attachStoreSubscription();
    return () => {
      engine.dispose();
    };
  }, [engine]);

  const workspaceValue = React.useMemo<WorkspaceContextValue>(
    () => ({ engine, hubClient }),
    [engine, hubClient],
  );

  return <WorkspaceContext.Provider value={workspaceValue}>{children}</WorkspaceContext.Provider>;
}

const NOOP_UNSUB = (): void => {};

export function useOptionalWorkspace(): WorkspaceContextValue | null {
  return React.useContext(WorkspaceContext);
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = React.useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace 必须在 FeatureWorkspaceProvider 内调用');
  }
  return ctx;
}

/** 按局部 scope 窄订阅引擎更新，避免任意单点写入触发全站 O(N) 重绘。 */
export function useWorkspaceScope(scope: string): number {
  const { engine } = useWorkspace();
  const subscribe = React.useCallback(
    (listener: () => void) => engine.subscribeScope(scope, listener),
    [engine, scope],
  );
  const getSnapshot = React.useCallback(() => engine.getScopeVersion(scope), [engine, scope]);
  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 在可能脱离 FeatureWorkspaceProvider 单独渲染的组件内安全订阅 scope。 */
export function useOptionalWorkspaceScope(scope: string): number {
  const ctx = useOptionalWorkspace();
  const subscribe = React.useCallback(
    (listener: () => void) => (ctx ? ctx.engine.subscribeScope(scope, listener) : NOOP_UNSUB),
    [ctx, scope],
  );
  const getSnapshot = React.useCallback(
    () => (ctx ? ctx.engine.getScopeVersion(scope) : 0),
    [ctx, scope],
  );
  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 订阅指定停止任务键是否处于防重入执行态。 */
export function useIsStopping(key: string): boolean {
  const { engine } = useWorkspace();
  const subscribe = React.useCallback(
    (listener: () => void) => engine.subscribeScope('stopping', listener),
    [engine],
  );
  const getSnapshot = React.useCallback(() => engine.isStopping(key), [engine, key]);
  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
