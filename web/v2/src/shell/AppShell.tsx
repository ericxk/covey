/**
 * 方案 A「静默舱」主壳（AppShell）：
 * - 桌面（>=768px）：262px 左树 + 38px 顶栏 + 主舞台 + RightRailHost（单槽浮层或并排对照）；
 * - 手机（<768px）：46px 顶栏 + 主舞台 + 固定三 Tab 底栏（驾驶舱 / 管家 / 全部话题，触控区 >=44px）；
 * - 顶置全局横幅：wsClient 3 次熔断手动刷新横幅、hub_restarting 静默宽限提示与 SW 温和刷新提示。
 */
import * as React from 'react';
import { ErrorBoundary, type FallbackProps } from 'react-error-boundary';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { AlertTriangle, Bot, Compass, List, RefreshCw } from 'lucide-react';
import type { HubClient } from '@v2/net';
import {
  useConnMeta,
  usePendingQuestionIds,
  useRightRail,
  useShellUi,
  useStore,
} from '@v2/store';
import {
  Badge,
  Button,
  cn,
  Drawer,
  DrawerContent,
  RouteCloseGuard,
  Toaster,
  TooltipProvider,
} from '@v2/ui';
import { CommandPalette } from './CommandPalette';
import { LeftTree } from './LeftTree';
import { RightRailHost } from './RightRailHost';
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
        工作台主壳与其他标签页不受影响，你可以重试或回到驾驶舱：{detail}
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
          回到驾驶舱
        </Button>
      </div>
    </div>
  );
}

export interface AppShellProps {
  hubClient?: HubClient;
  onManualResync?: () => void;
  swUpdateReady?: boolean;
  onApplySwUpdate?: () => void;
}

export function AppShell({
  hubClient,
  onManualResync,
  swUpdateReady,
  onApplySwUpdate,
}: AppShellProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const ui = useShellUi();
  const conn = useConnMeta();
  const rightRail = useRightRail();
  const pendingQuestions = usePendingQuestionIds();

  // 手机端左侧导航抽屉与底部右栏 Sheet 互斥
  React.useEffect(() => {
    if (rightRail.slot !== null && ui.mobileSidebarOpen) {
      store.setMobileSidebarOpen(false);
    }
  }, [rightRail.slot, store, ui.mobileSidebarOpen]);

  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.isComposing || e.keyCode === 229) return;
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        store.setCommandPaletteOpen(!store.getShellUi().commandPaletteOpen);
        return;
      }
      if (e.key === 'Escape' && !e.defaultPrevented && !store.getShellUi().commandPaletteOpen) {
        const isWide =
          typeof window !== 'undefined' && typeof window.matchMedia === 'function'
            ? window.matchMedia('(min-width: 1024px)').matches
            : true;
        const effectiveSplit = store.getRightRail().splitMode && isWide;
        store.closeRightRailOverlay(effectiveSplit);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [store]);

  const handleOpenMobileMenu = React.useCallback((): void => {
    store.closeRightRail();
    store.setMobileSidebarOpen(true);
  }, [store]);

  const navMobileTab = (
    path: string,
    tab: { id: string; title: string; kind: 'cockpit' | 'butler' | 'other' },
  ): void => {
    store.setMobileSidebarOpen(false);
    store.openWorkTab({ ...tab, path, preview: false });
    navigate(path);
  };

  return (
    <TooltipProvider>
      <div
        data-v2-root="true"
        className="flex h-dvh w-screen overflow-hidden bg-page text-ink"
      >
        <RouteCloseGuard
          open={ui.mobileSidebarOpen}
          onClose={() => store.setMobileSidebarOpen(false)}
        />
        <RouteCloseGuard
          open={ui.commandPaletteOpen}
          onClose={() => store.setCommandPaletteOpen(false)}
        />

        {/* 桌面端 262px 固定左树 */}
        <div className="hidden h-full md:flex">
          <LeftTree />
        </div>

        {/* 手机端左侧导航抽屉 */}
        <Drawer
          side="left"
          open={ui.mobileSidebarOpen}
          onOpenChange={(open) => {
            if (open) store.closeRightRail();
            store.setMobileSidebarOpen(open);
          }}
        >
          <DrawerContent title="导航" noPadding>
            <LeftTree
              className="w-full border-r-0"
              onNavigateDone={() => store.setMobileSidebarOpen(false)}
            />
          </DrawerContent>
        </Drawer>

        {/* 右侧主工作舞台 */}
        <div className="flex min-w-0 flex-1 flex-col bg-page">
          <TopTabBar onOpenMobileMenu={handleOpenMobileMenu} />

          {/* 3 次 resync_required 熔断横幅 / 离线与 4009 接管横幅 / 平滑更新宽限横幅 */}
          {conn.connState === 'halted' ? (
            <div
              role="alert"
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
              className="flex flex-wrap items-center justify-between gap-2 border-b border-warn-line bg-warn-tint px-4 py-2 text-[13px] text-warn-ink"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="size-4 shrink-0" />
                <span>{conn.resyncError || '与服务的实时连接已断开，请检查网络或重新连接。'}</span>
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
              className="flex items-center justify-between gap-2 border-b border-brand-line bg-brand-tint px-4 py-1.5 text-[12px] text-brand-ink"
            >
              <span>服务正在平滑更新，连接将在数秒内自动恢复，无需刷新。</span>
            </div>
          ) : null}

          {/* Service Worker 新版本温和提示 */}
          {swUpdateReady && onApplySwUpdate ? (
            <div
              role="status"
              className="flex items-center justify-between gap-2 border-b border-line bg-surface px-4 py-1.5 text-[12px] text-ink-2"
            >
              <span>网页工作台有新版本可用，保存输入后可立即切换。</span>
              <Button variant="brand" size="sm" onClick={onApplySwUpdate}>
                立即刷新
              </Button>
            </div>
          ) : null}

          {/* 主内容列 + 全局右侧单槽 / 并排对照 */}
          <div className="relative flex min-h-0 flex-1 overflow-hidden">
            <main className="min-h-0 min-w-0 flex-1 overflow-y-auto px-4 py-5 md:px-6">
              <div className="mx-auto max-w-[820px]">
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
            <RightRailHost />
          </div>

          {/* 手机 390px 三 Tab 底栏（每项触控区 >= 44px） */}
          <nav
            aria-label="底部导航"
            className="grid shrink-0 grid-cols-3 border-t border-line bg-surface pb-[var(--v2-sa-b)] md:hidden"
          >
            <button
              type="button"
              onClick={() => navMobileTab('/', { id: 'cockpit', title: '驾驶舱', kind: 'cockpit' })}
              className={cn(
                'v2-focus flex min-h-[52px] cursor-pointer flex-col items-center justify-center gap-0.5 border-0 bg-transparent text-[11px] font-medium',
                location.pathname === '/' ? 'text-brand-ink' : 'text-ink-3',
              )}
            >
              <span className="relative inline-flex items-center">
                <Compass className="size-5" />
                {pendingQuestions.length > 0 ? (
                  <Badge
                    count={pendingQuestions.length}
                    tone="warn"
                    className="absolute -top-1.5 -right-4 h-4 px-1 text-[10px]"
                  />
                ) : null}
              </span>
              <span>驾驶舱</span>
            </button>
            <button
              type="button"
              onClick={() =>
                navMobileTab('/butler', { id: 'butler', title: '管家', kind: 'butler' })
              }
              className={cn(
                'v2-focus flex min-h-[52px] cursor-pointer flex-col items-center justify-center gap-0.5 border-0 bg-transparent text-[11px] font-medium',
                location.pathname === '/butler' ? 'text-brand-ink' : 'text-ink-3',
              )}
            >
              <Bot className="size-5" />
              <span>管家</span>
            </button>
            <button
              type="button"
              onClick={() =>
                navMobileTab('/topics', { id: 'topics', title: '全部话题', kind: 'other' })
              }
              className={cn(
                'v2-focus flex min-h-[52px] cursor-pointer flex-col items-center justify-center gap-0.5 border-0 bg-transparent text-[11px] font-medium',
                location.pathname === '/topics' || location.pathname.startsWith('/topics/')
                  ? 'text-brand-ink'
                  : 'text-ink-3',
              )}
            >
              <List className="size-5" />
              <span>全部话题</span>
            </button>
          </nav>
        </div>

        <CommandPalette hubClient={hubClient} />
        <Toaster theme={ui.theme} />
      </div>
    </TooltipProvider>
  );
}
