/**
 * 工作台业务上下文（FeatureWorkspaceProvider）：
 * 在 routes.tsx 主壳层外包一层稳定 Context，向所有业务视图与右侧单槽提供统一 MockWorkspaceEngine 实例。
 */
import * as React from 'react';
import type { HubClient } from '@v2/net';
import { useStore } from '@v2/store';
import { MockWorkspaceEngine } from './mockWorkspace';

interface WorkspaceContextValue {
  engine: MockWorkspaceEngine;
  hubClient: HubClient;
  newTopicOpen: boolean;
  newTopicProjectId: string | null;
  openNewTopicDialog: (projectId?: string | null) => void;
  closeNewTopicDialog: () => void;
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
    () => new MockWorkspaceEngine(store, hubClient),
    [store, hubClient],
  );
  const [newTopicState, setNewTopicState] = React.useState<{
    open: boolean;
    projectId: string | null;
  }>({ open: false, projectId: null });

  const openNewTopicDialog = React.useCallback((projectId: string | null = null) => {
    setNewTopicState({ open: true, projectId });
  }, []);

  const closeNewTopicDialog = React.useCallback(() => {
    setNewTopicState((prev) => ({ ...prev, open: false }));
  }, []);

  const value = React.useMemo<WorkspaceContextValue>(
    () => ({
      engine,
      hubClient,
      newTopicOpen: newTopicState.open,
      newTopicProjectId: newTopicState.projectId,
      openNewTopicDialog,
      closeNewTopicDialog,
    }),
    [
      engine,
      hubClient,
      newTopicState.open,
      newTopicState.projectId,
      openNewTopicDialog,
      closeNewTopicDialog,
    ],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = React.useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace 必须在 FeatureWorkspaceProvider 内调用');
  }
  return ctx;
}

/** 订阅 MockWorkspaceEngine 版本号，保证业务详情变更后精确重绘。 */
export function useWorkspaceVersion(): number {
  const { engine } = useWorkspace();
  return React.useSyncExternalStore(engine.subscribe, engine.getVersion);
}
