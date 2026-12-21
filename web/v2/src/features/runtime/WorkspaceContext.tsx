/**
 * 工作台业务上下文（FeatureWorkspaceProvider）：
 * - WorkspaceContext 仅持有稳定不变的 engine 与 hubClient 引用；
 * - NewTopicDialog 的开关状态独立拆分至专用 Context，开关弹窗绝不触发业务页面与列表重绘；
 * - 提供按 scope 窄订阅（useWorkspaceScope）与停止中防重入订阅（useIsStopping）。
 */
import * as React from 'react';
import type { HubClient } from '@v2/net';
import { useStore } from '@v2/store';
import { MockWorkspaceEngine } from './mockWorkspace';

interface WorkspaceContextValue {
  engine: MockWorkspaceEngine;
  hubClient: HubClient;
}

interface NewTopicDialogActionsValue {
  openNewTopicDialog: (projectId?: string | null) => void;
  closeNewTopicDialog: () => void;
}

interface NewTopicDialogStateValue {
  open: boolean;
  projectId: string | null;
}

const WorkspaceContext = React.createContext<WorkspaceContextValue | null>(null);
const NewTopicDialogActionsContext = React.createContext<NewTopicDialogActionsValue | null>(null);
const NewTopicDialogStateContext = React.createContext<NewTopicDialogStateValue>({
  open: false,
  projectId: null,
});

export function FeatureWorkspaceProvider({
  hubClient,
  children,
}: {
  hubClient: HubClient;
  children: React.ReactNode;
}): React.ReactElement {
  const store = useStore();
  const engine = React.useMemo(
    () => new MockWorkspaceEngine(store, hubClient),
    [store, hubClient],
  );

  React.useEffect(() => {
    engine.attachStoreSubscription();
    return () => {
      engine.dispose();
    };
  }, [engine]);

  const [newTopicState, setNewTopicState] = React.useState<NewTopicDialogStateValue>({
    open: false,
    projectId: null,
  });

  const openNewTopicDialog = React.useCallback((projectId: string | null = null) => {
    setNewTopicState({ open: true, projectId });
  }, []);

  const closeNewTopicDialog = React.useCallback(() => {
    setNewTopicState((prev) => (prev.open ? { ...prev, open: false } : prev));
  }, []);

  const workspaceValue = React.useMemo<WorkspaceContextValue>(
    () => ({ engine, hubClient }),
    [engine, hubClient],
  );

  const dialogActionsValue = React.useMemo<NewTopicDialogActionsValue>(
    () => ({ openNewTopicDialog, closeNewTopicDialog }),
    [openNewTopicDialog, closeNewTopicDialog],
  );

  return (
    <WorkspaceContext.Provider value={workspaceValue}>
      <NewTopicDialogActionsContext.Provider value={dialogActionsValue}>
        <NewTopicDialogStateContext.Provider value={newTopicState}>
          {children}
        </NewTopicDialogStateContext.Provider>
      </NewTopicDialogActionsContext.Provider>
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = React.useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace 必须在 FeatureWorkspaceProvider 内调用');
  }
  return ctx;
}

export function useNewTopicDialogActions(): NewTopicDialogActionsValue {
  const ctx = React.useContext(NewTopicDialogActionsContext);
  if (!ctx) {
    throw new Error('useNewTopicDialogActions 必须在 FeatureWorkspaceProvider 内调用');
  }
  return ctx;
}

export function useNewTopicDialogState(): NewTopicDialogStateValue {
  return React.useContext(NewTopicDialogStateContext);
}

/** 按局部 scope 窄订阅引擎详情更新，避免任意单点写入触发全站 O(N) 重绘。 */
export function useWorkspaceScope(scope: string): number {
  const { engine } = useWorkspace();
  const subscribe = React.useCallback(
    (listener: () => void) => engine.subscribeScope(scope, listener),
    [engine, scope],
  );
  const getSnapshot = React.useCallback(() => engine.getScopeVersion(scope), [engine, scope]);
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

/** 兼容导出：全量引擎版本订阅（新页面优先使用 useWorkspaceScope 窄订阅）。 */
export function useWorkspaceVersion(): number {
  const { engine } = useWorkspace();
  return React.useSyncExternalStore(engine.subscribe, engine.getVersion);
}
