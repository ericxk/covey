/**
 * 方案 A「静默舱」38px 顶栏（手机 46px）：
 * 正式签与虚线预览签、统一顶栏运行态胶囊、⌘K 入口与右侧单槽开关。
 */
import * as React from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Activity, Menu, PanelRight, Search, X } from 'lucide-react';
import {
  useActiveRunIds,
  useConnMeta,
  useRightRail,
  useShellUi,
  useStore,
} from '@v2/store';
import { cn, IconButton } from '@v2/ui';
import { matchV2Route } from '../routeTable';

export interface TopTabBarProps {
  onOpenMobileMenu: () => void;
}

export function TopTabBar({ onOpenMobileMenu }: TopTabBarProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const ui = useShellUi();
  const conn = useConnMeta();
  const activeRuns = useActiveRunIds();
  const rightRail = useRightRail();

  React.useEffect(() => {
    store.syncActiveTabForPath(location.pathname);
  }, [location.pathname, store]);

  const handleCloseTab = (e: React.MouseEvent, tabId: string): void => {
    e.stopPropagation();
    const closedTab = ui.tabs.find((item) => item.id === tabId);
    const wasCurrentRoute = closedTab?.path === location.pathname;
    const nextActiveId = store.closeWorkTab(tabId);
    if (wasCurrentRoute) {
      const nextTab = store.getShellUi().tabs.find((item) => item.id === nextActiveId);
      if (nextTab && nextTab.path !== location.pathname) {
        navigate(nextTab.path);
      }
    }
  };

  const handleToggleRuntime = (): void => {
    if (rightRail.slot === 'runtime') {
      store.closeRightRail();
      return;
    }
    store.openRightRail('runtime', 'global', { title: '运行监视' });
  };

  const connLabel =
    conn.connState === 'live'
      ? activeRuns.length > 0
        ? `在做 ${activeRuns.length}`
        : '在线'
      : conn.connState === 'grace'
        ? '更新重连中'
        : conn.connState === 'halted'
          ? '同步已暂停'
          : conn.connState === 'offline'
            ? '离线'
            : '连接中';

  const connDot =
    conn.connState === 'live'
      ? activeRuns.length > 0
        ? 'bg-brand'
        : 'bg-ok'
      : conn.connState === 'halted' || conn.connState === 'offline'
        ? 'bg-err'
        : 'bg-warn';

  const mobileTitle =
    ui.tabs.find((t) => t.path === location.pathname)?.title ??
    matchV2Route(location.pathname)?.def.title ??
    'Covey';

  return (
    <header className="flex h-[46px] shrink-0 items-center justify-between gap-2 border-b border-line bg-page px-2 md:h-[38px] md:px-3">
      <div className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
        <IconButton
          label="打开导航"
          size="sm"
          onClick={onOpenMobileMenu}
          className="md:hidden"
        >
          <Menu />
        </IconButton>

        {/* 桌面工作标签栏（正式签实边，预览签松石墨绿虚线边） */}
        <div
          role="tablist"
          aria-label="工作标签"
          className="hidden min-w-0 items-center gap-1 md:flex"
        >
          {ui.tabs.map((tab) => {
            const active = location.pathname === tab.path;
            return (
              <div
                key={tab.id}
                role="tab"
                aria-selected={active}
                tabIndex={0}
                onClick={() => {
                  store.openWorkTab(tab);
                  navigate(tab.path);
                }}
                onDoubleClick={() => store.promoteWorkTab(tab.id)}
                onKeyDown={(e) => {
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    store.openWorkTab(tab);
                    navigate(tab.path);
                  }
                }}
                className={cn(
                  'v2-focus group inline-flex h-7 max-w-[180px] shrink-0 cursor-pointer select-none items-center gap-1.5 rounded-[7px] px-2.5 text-[12px] whitespace-nowrap transition-colors duration-(--v2-dur-color)',
                  tab.preview
                    ? 'border border-dashed border-brand-line bg-brand-tint text-brand-ink'
                    : active
                      ? 'border border-line-strong bg-surface font-medium text-ink'
                      : 'border border-transparent bg-transparent text-ink-2 hover:bg-hover hover:text-ink',
                )}
              >
                <span className="truncate">{tab.title}</span>
                {tab.id !== 'cockpit' ? (
                  <button
                    type="button"
                    aria-label={`关闭 ${tab.title}`}
                    onClick={(e) => handleCloseTab(e, tab.id)}
                    className="v2-focus -mr-1 inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded-[4px] border-0 bg-transparent text-ink-3 hover:bg-hover-2 hover:text-ink"
                  >
                    <X className="size-3" />
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>

        {/* 手机端显示当前页标题 */}
        <span className="truncate text-[14px] font-semibold text-ink md:hidden">
          {mobileTitle}
        </span>
      </div>

      {/* 右侧统一运行态胶囊与快捷操作 */}
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          onClick={handleToggleRuntime}
          className={cn(
            'v2-focus v2-hit inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-[7px] border px-2.5 text-[12px] whitespace-nowrap transition-colors pointer-coarse:min-h-(--v2-hit)',
            rightRail.slot === 'runtime'
              ? 'border-brand bg-brand-tint font-medium text-brand-ink'
              : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
          )}
        >
          <span className={cn('size-2 rounded-full', connDot)} />
          <Activity className="size-3.5" />
          <span className="tabular-nums">{connLabel}</span>
        </button>

        <IconButton
          label="搜索命令面板"
          size="sm"
          onClick={() => store.setCommandPaletteOpen(true)}
          className="md:hidden"
        >
          <Search />
        </IconButton>

        <IconButton
          label={rightRail.slot ? '关闭右侧栏' : '打开运行监视'}
          size="sm"
          variant={rightRail.slot ? 'ghost' : 'quiet'}
          onClick={() => {
            if (rightRail.slot) {
              store.closeRightRail();
            } else {
              store.openRightRail('runtime', 'global', { title: '运行监视' });
            }
          }}
          className="hidden md:inline-flex"
        >
          <PanelRight />
        </IconButton>
      </div>
    </header>
  );
}
