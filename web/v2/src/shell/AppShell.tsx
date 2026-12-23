/**
 * 第一步主壳（AppShell）：
 * - 桌面（>=768px）：262px 左栏任务导航 + 38px 顶栏 + 主舞台；
 * - 手机（<768px）：46px 顶栏（菜单按钮 + 详情页返回任务列表）+ 左抽屉 + 全高主舞台；
 * - 顶置横幅：WS 断线 / 3 次熔断 / 平滑重启宽限 + 主进程离线/陈旧数据横幅 + SW 更新提示。
 */
import * as React from 'react';
import { ErrorBoundary, type FallbackProps } from 'react-error-boundary';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import type { AuthMeResponse } from '@v2/shared';
import type { HubClient } from '@v2/net';
import { useConnMeta, useShellUi, useStore } from '@v2/store';
import {
  Button,
  Drawer,
  DrawerContent,
  RouteCloseGuard,
  switchTheme,
  Toaster,
  TooltipProvider,
} from '@v2/ui';
import { BridgeStatusBanner } from '@v2/features/runtime';
import {
  applyDensityToDocument,
  applyThemeToDocument,
  resolveEffectiveTheme,
} from './appearance';
import { CommandPalette } from './CommandPalette';
import { LeftTree } from './LeftTree';
import { RuntimeDrawerHost } from './RuntimeDrawer';
import { TopTabBar } from './TopTabBar';

function OutletErrorFallback({
  error,
  resetErrorBoundary,
  onGoHome,
}: FallbackProps & { onGoHome: () => void }): React.ReactElement {
  const detail = error instanceof Error ? error.message : String(error ?? '未知异常');
  return (
    <div className="flex flex-col gap-3 rounded-card border border-err-line bg-surface p-5 shadow-card">
      <div className="flex items-center gap-2 text-[15px] font-semibold text-err-ink">
        <AlertTriangle className="size-4 shrink-0" />
        <span>当前页面视图渲染失败</span>
      </div>
      <p className="m-0 text-[13px] text-ink-2">
        你可以重试渲染或回到任务列表，服务端数据不受影响：{detail}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button variant="brand" size="sm" onClick={resetErrorBoundary}>
          重试视图
        </Button>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            resetErrorBoundary();
            onGoHome();
          }}
        >
          回到任务列表
        </Button>
      </div>
    </div>
  );
}

export interface AppShellProps {
  hubClient?: HubClient;
  authMe?: AuthMeResponse | null;
  onLogout?: () => Promise<void>;
  onManualResync?: () => void;
  swUpdateReady?: boolean;
  onApplySwUpdate?: () => void;
}

export function AppShell({
  hubClient,
  authMe,
  onLogout,
  onManualResync,
  swUpdateReady,
  onApplySwUpdate,
}: AppShellProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const ui = useShellUi();
  const conn = useConnMeta();

  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229) return;
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        store.setCommandPaletteOpen(!store.getShellUi().commandPaletteOpen);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [store]);

  // 应用挂载及外观状态变更时兜底同步 DOM 属性，确保即使外部预绘脚本未执行也不会出现浮层与页面脱节
  React.useLayoutEffect(() => {
    applyThemeToDocument(ui.themePreference, ui.theme, { persist: false });
    applyDensityToDocument(ui.density, { persist: false });
  }, [ui.density, ui.theme, ui.themePreference]);

  React.useEffect(() => {
    if (ui.themePreference !== 'system') return undefined;
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const sync = (): void => {
      const nextResolved = resolveEffectiveTheme('system', mq.matches);
      if (store.getShellUi().theme === nextResolved) return;
      switchTheme(() => {
        applyThemeToDocument('system', nextResolved);
        store.setThemePreference('system', nextResolved);
      });
    };
    sync();
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, [store, ui.themePreference]);

  const handleOpenMobileMenu = React.useCallback((): void => {
    store.setMobileSidebarOpen(true);
  }, [store]);

  return (
    <TooltipProvider>
      <div
        data-v2-root="true"
        className="relative flex h-dvh w-screen overflow-hidden bg-page text-ink"
      >
        <RouteCloseGuard
          open={ui.mobileSidebarOpen}
          onClose={() => store.setMobileSidebarOpen(false)}
        />
        <RouteCloseGuard
          open={ui.commandPaletteOpen}
          onClose={() => store.setCommandPaletteOpen(false)}
        />

        {/* 桌面端 262px 固定左栏 */}
        <div className="hidden h-full md:flex">
          <LeftTree authMe={authMe} onLogout={onLogout} />
        </div>

        {/* 手机端左侧导航抽屉 */}
        <Drawer
          side="left"
          open={ui.mobileSidebarOpen}
          onOpenChange={(open) => {
            store.setMobileSidebarOpen(open);
          }}
        >
          <DrawerContent title="任务导航" noPadding>
            <LeftTree
              authMe={authMe}
              onLogout={onLogout}
              className="w-full border-r-0"
              onNavigateDone={() => store.setMobileSidebarOpen(false)}
            />
          </DrawerContent>
        </Drawer>

        {/* 右侧主舞台 */}
        <div className="flex min-w-0 flex-1 flex-col bg-page">
          <TopTabBar
            onOpenMobileMenu={handleOpenMobileMenu}
            onManualResync={onManualResync}
          />

          {/* WS 断线 / 3 次熔断 / 平滑重启宽限横幅 */}
          {conn.connState === 'halted' ? (
            <div
              role="alert"
              data-ws-banner="halted"
              className="flex flex-wrap items-center justify-between gap-2 border-b border-err-line bg-err-tint px-4 py-2 text-[13px] text-err-ink"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="size-4 shrink-0" />
                <span>
                  同步连续重试 {conn.resyncAttempts} 次仍未恢复，已暂停自动重连
                  {conn.resyncError ? `（${conn.resyncError}）` : ''}。
                </span>
              </div>
              {onManualResync ? (
                <Button variant="danger" size="sm" onClick={onManualResync}>
                  <RefreshCw className="size-3.5" />
                  手动刷新
                </Button>
              ) : null}
            </div>
          ) : conn.connState === 'offline' ? (
            <div
              role="alert"
              data-ws-banner="offline"
              className="flex flex-wrap items-center justify-between gap-2 border-b border-warn-line bg-warn-tint px-4 py-2 text-[13px] text-warn-ink"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="size-4 shrink-0" />
                <span>{conn.resyncError || '与直连服务的实时连接已断开，请检查网络或重新连接。'}</span>
              </div>
              {onManualResync ? (
                <Button variant="secondary" size="sm" onClick={onManualResync}>
                  <RefreshCw className="size-3.5" />
                  重新连接
                </Button>
              ) : null}
            </div>
          ) : conn.connState === 'grace' ? (
            <div
              role="status"
              data-ws-banner="grace"
              className="flex items-center justify-between gap-2 border-b border-brand-line bg-brand-tint px-4 py-1.5 text-[12px] text-brand-ink"
            >
              <span>服务正在平滑重启，连接将在数秒内自动恢复，无需手动刷新。</span>
            </div>
          ) : null}

          {/* 主进程离线 >30 秒 / >10 分钟 / 对账降级横幅 */}
          <BridgeStatusBanner onManualResync={onManualResync} />

          {/* Service Worker 新版本温和提示 */}
          {swUpdateReady && onApplySwUpdate ? (
            <div
              role="status"
              className="flex items-center justify-between gap-2 border-b border-line bg-surface px-4 py-1.5 text-[12px] text-ink-2"
            >
              <span>页面有新版本可用，保存输入后可立即切换。</span>
              <Button variant="brand" size="sm" onClick={onApplySwUpdate}>
                立即刷新
              </Button>
            </div>
          ) : null}

          {/* 主内容列 + 桌面右侧「运行」抽屉 */}
          <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
            <main className="relative min-h-0 min-w-0 flex-1 overflow-y-auto px-4 py-5 md:px-6">
              <div className="mx-auto max-w-[880px]">
                <ErrorBoundary
                  resetKeys={[location.pathname, location.search]}
                  fallbackRender={(fallbackProps) => (
                    <OutletErrorFallback
                      {...fallbackProps}
                      onGoHome={() => navigate('/', { replace: true })}
                    />
                  )}
                >
                  <Outlet />
                </ErrorBoundary>
              </div>
            </main>
            <RuntimeDrawerHost />
          </div>
        </div>

        <CommandPalette hubClient={hubClient} />
        <Toaster theme={ui.theme} />
      </div>
    </TooltipProvider>
  );
}
