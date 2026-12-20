/**
 * 方案 A「静默舱」主壳（AppShell）：
 * - 桌面（>=768px）：262px 左树 + 38px 顶栏 + 主舞台 + RightRailHost（单槽浮层或并排对照）；
 * - 手机（<768px）：46px 顶栏 + 主舞台 + 固定三 Tab 底栏（驾驶舱 / 管家 / 全部话题，触控区 >=44px）；
 * - 顶置全局横幅：wsClient 3 次熔断手动刷新横幅、hub_restarting 静默宽限提示与 SW 温和刷新提示。
 */
import * as React from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { AlertTriangle, Bot, Compass, List, RefreshCw } from 'lucide-react';
import type { HubClient } from '@v2/net';
import { useMeta, usePendingQuestionIds, useShellUi, useStore } from '@v2/store';
import { Badge, Button, cn, Drawer, DrawerContent, Toaster, TooltipProvider } from '@v2/ui';
import { CommandPalette } from './CommandPalette';
import { LeftTree } from './LeftTree';
import { RightRailHost } from './RightRailHost';
import { TopTabBar } from './TopTabBar';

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
  const meta = useMeta();
  const pendingQuestions = usePendingQuestionIds();

  React.useEffect(() => {
    const onKeyDown = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        store.setCommandPaletteOpen(!store.getShellUi().commandPaletteOpen);
        return;
      }
      if (e.key === 'Escape' && !store.getShellUi().commandPaletteOpen) {
        store.closeRightRailOverlay();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [store]);

  const navMobileTab = (
    path: string,
    tab: { id: string; title: string; kind: 'cockpit' | 'butler' | 'other' },
  ): void => {
    store.openWorkTab({ ...tab, path, preview: false });
    navigate(path);
  };

  return (
    <TooltipProvider>
      <div
        data-v2-root="true"
        className="flex h-dvh w-screen overflow-hidden bg-page text-ink"
      >
        {/* 桌面端 262px 固定左树 */}
        <div className="hidden h-full md:flex">
          <LeftTree />
        </div>

        {/* 手机端导航抽屉 */}
        <Drawer
          side="right"
          open={ui.mobileSidebarOpen}
          onOpenChange={(open) => store.setMobileSidebarOpen(open)}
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
          <TopTabBar onOpenMobileMenu={() => store.setMobileSidebarOpen(true)} />

          {/* 3 次 resync_required 熔断横幅 */}
          {meta.connState === 'halted' ? (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-err-tint px-4 py-2 text-[13px] text-err-ink"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle className="size-4 shrink-0" />
                <span>
                  同步连续重试 {meta.resyncAttempts} 次仍未恢复，已暂停自动重连
                  {meta.resyncError ? `（${meta.resyncError}）` : ''}。
                </span>
              </div>
              {onManualResync ? (
                <Button variant="danger" size="sm" onClick={onManualResync}>
                  <RefreshCw className="size-3.5" />
                  手动刷新
                </Button>
              ) : null}
            </div>
          ) : meta.connState === 'grace' ? (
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
                <Outlet />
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
