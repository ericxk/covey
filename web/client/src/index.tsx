import React from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { ErrorBoundary } from 'react-error-boundary';

import { AppContainer } from '@lark-apaas/client-toolkit/components/AppContainer';
import { ErrorRender } from '@lark-apaas/client-toolkit/components/ErrorRender';

import RoutesComponent from './app.tsx';
import './index.css';
import { createPortal } from 'react-dom';
import { Toaster } from '@client/src/components/ui/sonner';
import { primeBoot } from '@client/src/cv/snapCache';
import { seedBootMeta } from '@client/src/hooks/use-workbench';

const CLIENT_BASE_PATH = process.env.CLIENT_BASE_PATH || '/';

const MainApp = () => {
  return (
    // 导航不放进 startTransition（T1081）：react-router 默认把切页包成过渡，点了以后旧页面一直留着、高亮也不变，直到新页面整页渲染完。
    // 关掉以后切页马上提交新壳（新页面由分段取数、虚拟列表、保活池保证首帧快），点了就有反馈
    <BrowserRouter basename={CLIENT_BASE_PATH} useTransitions={false}>
      <AppContainer defaultTheme="light">
        <ErrorBoundary
          fallbackRender={({ error, resetErrorBoundary }) => (
            <ErrorRender
              error={error as Error}
              resetErrorBoundary={resetErrorBoundary}
            />
          )}
        >
          <RoutesComponent />
          {createPortal(<Toaster />, document.body)}
        </ErrorBoundary>
      </AppContainer>
    </BrowserRouter>
  );
};

// 先读本地快照（IndexedDB，最多等 150 毫秒，cv/snapCache.ts primeBoot）再画：冷启第一帧就有上次的看板、大厅和最近的话题
void primeBoot().finally(() => {
  seedBootMeta();
  createRoot(document.getElementById('root')!).render(<MainApp />);
});
