/**
 * 第一步顶栏（TopTabBar）：
 * - 桌面 38px：工作标签栏（任务列表 + 已打开任务详情）与实时状态胶囊；
 * - 手机 46px：左侧菜单按钮 + 详情页返回任务列表按钮 + 当前页标题 + 搜索与连接状态胶囊。
 */
import * as React from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeft, Menu, RefreshCw, Search, X } from 'lucide-react';
import {
  useActiveRunIds,
  useBridgeMeta,
  useConnMeta,
  useShellUi,
  useStore,
} from '@v2/store';
import { cn, IconButton } from '@v2/ui';
import { evaluateBridgeHealth } from '@v2/features/runtime';
import { matchV2Route } from '../routeTable';
import { AppearancePopover } from './AppearancePopover';
import { RuntimeTriggerButton } from './RuntimeDrawer';

export interface TopTabBarProps {
  onOpenMobileMenu: () => void;
  onManualResync?: () => void;
}

export function TopTabBar({
  onOpenMobileMenu,
  onManualResync,
}: TopTabBarProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const ui = useShellUi();
  const conn = useConnMeta();
  const { bridge } = useBridgeMeta();
  const activeRuns = useActiveRunIds();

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

  const bridgeHealth = evaluateBridgeHealth(bridge);
  const connLabel =
    conn.connState === 'halted'
      ? '同步已暂停'
      : conn.connState === 'offline'
        ? '已断开'
        : conn.connState === 'grace'
          ? '重启重连中'
          : bridgeHealth.level === 'stale'
            ? '主进程离线较久'
            : bridgeHealth.level === 'offline'
              ? '主进程离线'
              : bridgeHealth.level === 'degraded'
                ? '对账降级'
                : conn.connState === 'live'
                  ? activeRuns.length > 0
                    ? `在做 ${activeRuns.length}`
                    : '在线'
                  : '连接中';

  const connDot =
    conn.connState === 'halted' || conn.connState === 'offline' || bridgeHealth.level === 'stale'
      ? 'bg-err'
      : bridgeHealth.level !== 'ok'
        ? 'bg-warn'
        : conn.connState === 'live'
          ? activeRuns.length > 0
            ? 'bg-brand'
            : 'bg-ok'
          : 'bg-warn';

  const isTopicDetail = location.pathname.startsWith('/topics/');
  const mobileTitle =
    ui.tabs.find((t) => t.path === location.pathname)?.title ??
    matchV2Route(location.pathname)?.def.title ??
    '任务列表';

  return (
    <header className="flex h-[50px] shrink-0 items-center justify-between gap-1.5 border-b border-line bg-page px-1.5 md:h-[38px] md:gap-2 md:px-3">
      <div className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto md:gap-1">
        <IconButton
          label="打开导航"
          size="sm"
          onClick={onOpenMobileMenu}
          className="size-11 md:hidden"
        >
          <Menu />
        </IconButton>

        {isTopicDetail ? (
          <button
            type="button"
            onClick={() => navigate('/')}
            className="v2-focus v2-hit inline-flex min-h-11 shrink-0 cursor-pointer items-center gap-1 rounded-[7px] border-0 bg-transparent px-1.5 text-[13px] font-medium text-ink-2 hover:bg-hover hover:text-ink md:hidden"
          >
            <ArrowLeft className="size-4" />
            <span>列表</span>
          </button>
        ) : null}

        {/* 桌面工作标签栏 */}
        <div
          role="tablist"
          aria-label="工作标签"
          className="hidden min-w-0 items-center gap-1 md:flex"
        >
          {ui.tabs.map((tab) => {
            const active =
              location.pathname === tab.path ||
              (tab.id === 'cockpit' &&
                (location.pathname === '/' || location.pathname === '/topics'));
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

      {/* 右侧状态胶囊、运行抽屉、手机外观与快捷搜索 */}
      <div className="flex shrink-0 items-center gap-0.5 md:gap-1.5">
        <button
          type="button"
          onClick={onManualResync}
          disabled={!onManualResync}
          aria-label={`连接状态：${connLabel}`}
          title={bridgeHealth.message || `连接状态：${connLabel}（点击重新同步）`}
          className={cn(
            'v2-focus v2-hit group inline-flex min-h-11 shrink-0 cursor-pointer items-center justify-center rounded-ctl border-0 bg-transparent p-0 text-[12px] whitespace-nowrap text-ink-2 transition-colors md:h-7 md:min-h-0 md:min-w-0',
            isTopicDetail ? 'min-w-11' : 'max-w-[116px] md:max-w-none',
          )}
        >
          <span
            className={cn(
              'inline-flex h-7 items-center justify-center gap-1.5 rounded-[7px] border border-line bg-surface transition-colors group-hover:border-line-strong group-hover:bg-hover group-hover:text-ink',
              isTopicDetail ? 'w-7 px-0 md:w-auto md:px-2.5' : 'max-w-full px-2 md:px-2.5',
            )}
          >
            <span className={cn('size-2 shrink-0 rounded-full', connDot)} />
            <span
              className={cn(
                'truncate tabular-nums',
                isTopicDetail && 'hidden md:inline',
              )}
            >
              {connLabel}
            </span>
            {onManualResync ? (
              <RefreshCw
                className={cn(
                  'size-3 shrink-0 text-ink-3',
                  isTopicDetail ? 'hidden md:inline' : 'hidden sm:inline',
                )}
              />
            ) : null}
          </span>
        </button>

        <RuntimeTriggerButton />

        <AppearancePopover placement="topbar" className="md:hidden" />

        <IconButton
          label="搜索任务"
          size="sm"
          onClick={() => store.setCommandPaletteOpen(true)}
          className="size-11 md:hidden"
        >
          <Search />
        </IconButton>
      </div>
    </header>
  );
}
