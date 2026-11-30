import React from 'react';
import { createRoot } from 'react-dom/client';
import { createPortal } from 'react-dom';
import { BrowserRouter } from 'react-router-dom';
import { ErrorBoundary } from 'react-error-boundary';

import { AppContainer } from './AppContainer';
import { ErrorRender } from './ErrorRender';
import RoutesComponent from '../app.tsx';
import './index.css';
import { Toaster } from '@client/src/components/ui/sonner';
import { primeBoot } from '@client/src/cv/snapCache';
import { seedBootMeta } from '@client/src/hooks/use-workbench';

const MainApp = () => (
  // 同妙搭的入口（client/src/index.tsx）：导航不放进 startTransition，点了就提交新壳（T1081）
  <BrowserRouter basename="/" useTransitions={false}>
    <AppContainer defaultTheme="light">
      <ErrorBoundary fallbackRender={({ error, resetErrorBoundary }) => <ErrorRender error={error as Error} resetErrorBoundary={resetErrorBoundary} />}>
        <RoutesComponent />
        {createPortal(<Toaster />, document.body)}
      </ErrorBoundary>
    </AppContainer>
  </BrowserRouter>
);

// 同妙搭的入口：先读本地快照（最多等 150 毫秒）再画
void primeBoot().finally(() => {
  seedBootMeta();
  createRoot(document.getElementById('root')!).render(<MainApp />);
});
