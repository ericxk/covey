/**
 * 第一步左栏导航（LeftTree）：
 * - 品牌 + 实时连接状态点 + 浅/深色切换；
 * - ⌘K 任务检索入口；
 * - 任务列表入口（带待处理问题数与在跑任务数徽标）；
 * - 置顶区 + 全部任务虚拟列表（单行 O(1) 窄订阅，使用派生运行态）；
 * - 底部当前配对设备与退出登录按钮。
 */
import * as React from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useVirtualizer } from '@tanstack/react-virtual';
import { List, LogOut, Moon, Pin, Search, Sun } from 'lucide-react';
import { STATE_LOOK, type AuthMeResponse } from '@v2/shared';
import {
  useActiveRunIds,
  useAllTopicIds,
  useBridgeMeta,
  useConnMeta,
  usePendingQuestionIds,
  usePinnedTopicIds,
  useShellUi,
  useStore,
  useTopic,
  useTopicTone,
} from '@v2/store';
import { Badge, cn, IconButton, switchTheme } from '@v2/ui';
import { evaluateBridgeHealth, getTopicStatusDotClass } from '@v2/features/runtime';
import { buildTopicPath } from '../routeTable';

function applyThemeToDocument(theme: 'light' | 'dark'): void {
  if (typeof document === 'undefined') return;
  const bg = theme === 'dark' ? '#111214' : '#F7F7F5';
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  root.style.backgroundColor = bg;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', bg);
  try {
    localStorage.setItem('covey.v2.theme', theme);
  } catch {
    /* ignore storage failures */
  }
}

const TopicLeafRow = React.memo(function TopicLeafRow({
  topicId,
  active,
  onSelect,
}: {
  topicId: string;
  active: boolean;
  onSelect: (topicId: string, title: string, num: number | null) => void;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  const tone = useTopicTone(topicId);
  if (!topic) return null;
  const dotClass = getTopicStatusDotClass(tone);
  const stateWord = STATE_LOOK[tone]?.word ?? '空闲';

  return (
    <button
      type="button"
      onClick={() => onSelect(topic.id, topic.title, topic.number)}
      className={cn(
        'v2-focus flex min-h-8 w-full cursor-pointer items-center gap-2 rounded-[8px] border-0 px-2 py-1 text-left text-[13px] transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
        active
          ? 'bg-surface font-semibold text-ink shadow-hairline'
          : 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink',
      )}
    >
      <span
        className={cn('size-[7px] shrink-0 rounded-full', dotClass)}
        aria-label={stateWord}
        title={stateWord}
      />
      {topic.number !== null ? (
        <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
          T{topic.number}
        </span>
      ) : null}
      <span className="min-w-0 flex-1 truncate">{topic.title || '未命名话题'}</span>
      {topic.unread ? (
        <span className="size-1.5 shrink-0 rounded-full bg-brand" aria-label="未读" />
      ) : null}
    </button>
  );
});

function useIsCoarsePointer(): boolean {
  const read = (): boolean =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(pointer: coarse)').matches;
  const [coarse, setCoarse] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(pointer: coarse)');
    const sync = (): void => setCoarse(mq.matches);
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);
  return coarse;
}

export interface LeftTreeProps {
  authMe?: AuthMeResponse | null;
  onLogout?: () => Promise<void>;
  onNavigateDone?: () => void;
  className?: string;
}

export function LeftTree({
  authMe,
  onLogout,
  onNavigateDone,
  className,
}: LeftTreeProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const conn = useConnMeta();
  const { bridge } = useBridgeMeta();
  const ui = useShellUi();
  const pendingQuestions = usePendingQuestionIds();
  const activeRuns = useActiveRunIds();
  const pinnedIds = usePinnedTopicIds();
  const allTopicIds = useAllTopicIds();
  const isCoarse = useIsCoarsePointer();
  const [loggingOut, setLoggingOut] = React.useState(false);

  const treeScrollRef = React.useRef<HTMLDivElement | null>(null);
  const aboveListRef = React.useRef<HTMLDivElement | null>(null);
  const listWrapRef = React.useRef<HTMLDivElement | null>(null);
  const [scrollMargin, setScrollMargin] = React.useState(0);

  React.useLayoutEffect(() => {
    const syncMargin = (): void => {
      const container = treeScrollRef.current;
      const listEl = listWrapRef.current;
      if (!container || !listEl) return;
      const nextMargin = Math.max(
        0,
        Math.round(
          listEl.getBoundingClientRect().top -
            container.getBoundingClientRect().top +
            container.scrollTop,
        ),
      );
      setScrollMargin((prev) => (prev === nextMargin ? prev : nextMargin));
    };
    syncMargin();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(syncMargin);
    if (treeScrollRef.current) ro.observe(treeScrollRef.current);
    if (aboveListRef.current) ro.observe(aboveListRef.current);
    if (listWrapRef.current) ro.observe(listWrapRef.current);
    return () => ro.disconnect();
  }, [isCoarse, pinnedIds.length]);

  const rowHeight = isCoarse ? 46 : 34;
  const listVirtualizer = useVirtualizer({
    count: allTopicIds.length,
    getScrollElement: () => treeScrollRef.current,
    estimateSize: () => rowHeight,
    scrollMargin,
    overscan: 8,
  });

  React.useEffect(() => {
    listVirtualizer.measure();
  }, [listVirtualizer, rowHeight]);

  const go = React.useCallback(
    (
      path: string,
      tab?: {
        id: string;
        title: string;
        kind: 'cockpit' | 'topic' | 'other';
        preview?: boolean;
        topicNumber?: number | null;
      },
    ) => {
      if (tab) {
        store.openWorkTab({
          id: tab.id,
          path,
          title: tab.title,
          kind: tab.kind,
          preview: Boolean(tab.preview),
          topicNumber: tab.topicNumber,
        });
      }
      navigate(path);
      onNavigateDone?.();
    },
    [navigate, onNavigateDone, store],
  );

  const openTopic = React.useCallback(
    (topicId: string, title: string, num: number | null) => {
      go(buildTopicPath(topicId), {
        id: `topic:${topicId}`,
        title: title || (num ? `T${num}` : '任务详情'),
        kind: 'topic',
        preview: true,
        topicNumber: num,
      });
    },
    [go],
  );

  const handleToggleTheme = (): void => {
    const next = ui.theme === 'dark' ? 'light' : 'dark';
    switchTheme(() => {
      applyThemeToDocument(next);
      store.setTheme(next);
    });
  };

  const handleLogoutClick = async (): Promise<void> => {
    if (!onLogout || loggingOut) return;
    setLoggingOut(true);
    try {
      await onLogout();
    } finally {
      setLoggingOut(false);
    }
  };

  const bridgeHealth = evaluateBridgeHealth(bridge);
  const connDot =
    conn.connState === 'halted' || conn.connState === 'offline' || bridgeHealth.level === 'stale'
      ? 'bg-err'
      : bridgeHealth.level !== 'ok'
        ? 'bg-warn'
        : conn.connState === 'live'
          ? 'bg-ok'
          : conn.connState === 'grace'
            ? 'bg-brand'
            : 'bg-warn';

  const isTasksActive = location.pathname === '/' || location.pathname === '/topics';

  return (
    <aside
      aria-label="主导航"
      className={cn(
        'flex h-full w-[262px] shrink-0 flex-col border-r border-line bg-page text-ink',
        className,
      )}
    >
      {/* 品牌与主题切换 */}
      <div className="flex shrink-0 items-center justify-between gap-2 px-3 pt-3 pb-2">
        <button
          type="button"
          onClick={() => go('/', { id: 'cockpit', title: '任务列表', kind: 'cockpit' })}
          className="v2-focus flex cursor-pointer items-center gap-2 rounded-[8px] border-0 bg-transparent px-1 py-0.5 text-[15px] font-semibold text-ink"
        >
          <span className="inline-flex size-6 items-center justify-center rounded-[7px] bg-brand text-[12px] font-semibold text-brand-fg">
            C
          </span>
          <span>Covey</span>
          <span
            className={cn('size-2 rounded-full', connDot)}
            title={
              bridgeHealth.message
                ? bridgeHealth.message
                : `连接状态：${conn.connState}`
            }
          />
        </button>
        <IconButton
          label={ui.theme === 'dark' ? '切换浅色主题' : '切换深色主题'}
          size="sm"
          onClick={handleToggleTheme}
        >
          {ui.theme === 'dark' ? <Sun /> : <Moon />}
        </IconButton>
      </div>

      {/* ⌘K 任务检索入口 */}
      <div className="shrink-0 px-2.5 pb-2.5">
        <button
          type="button"
          onClick={() => store.setCommandPaletteOpen(true)}
          className="v2-focus flex h-8 w-full cursor-pointer items-center gap-2 rounded-[8px] border border-line-strong bg-surface px-2.5 text-[12px] text-ink-3 transition-colors hover:bg-hover hover:text-ink pointer-coarse:h-(--v2-hit)"
        >
          <Search className="size-3.5 shrink-0" />
          <span className="flex-1 text-left">搜索任务或输入 T 号</span>
          <span className="rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-2">
            ⌘K
          </span>
        </button>
      </div>

      {/* 单滚动容器：任务列表入口 + 置顶 + 全部任务虚拟列表 */}
      <div
        ref={treeScrollRef}
        className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-2 pb-2"
      >
        <div ref={aboveListRef} className="flex shrink-0 flex-col gap-3">
          <nav className="flex flex-col gap-0.5" aria-label="核心视图">
            <button
              type="button"
              onClick={() => go('/', { id: 'cockpit', title: '任务列表', kind: 'cockpit' })}
              className={cn(
                'v2-focus flex min-h-8 w-full cursor-pointer items-center gap-2 rounded-[8px] border-0 px-2 py-1 text-left text-[13px] transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
                isTasksActive
                  ? 'bg-surface font-semibold text-ink shadow-hairline'
                  : 'bg-transparent font-normal text-ink-2 hover:bg-hover hover:text-ink',
              )}
            >
              <List className="size-4 shrink-0 text-ink-3" />
              <span className="min-w-0 flex-1 truncate">任务列表</span>
              {pendingQuestions.length > 0 ? (
                <Badge count={pendingQuestions.length} tone="warn" />
              ) : null}
              {activeRuns.length > 0 ? (
                <Badge count={activeRuns.length} tone="brand" />
              ) : null}
            </button>
          </nav>

          {/* 置顶区（空时不占空间） */}
          {pinnedIds.length > 0 ? (
            <section aria-label="置顶任务" className="flex flex-col gap-0.5">
              <div className="flex items-center gap-1 px-2 pb-0.5 text-[11px] font-semibold text-ink-3">
                <Pin className="size-3" />
                <span>置顶</span>
              </div>
              {pinnedIds.map((tid) => (
                <TopicLeafRow
                  key={tid}
                  topicId={tid}
                  active={location.pathname === buildTopicPath(tid)}
                  onSelect={openTopic}
                />
              ))}
            </section>
          ) : null}
        </div>

        {/* 全部任务虚拟列表 */}
        <section aria-label="任务导航" className="flex shrink-0 flex-col">
          <div className="flex shrink-0 items-center justify-between px-2 pb-1 text-[11px] font-semibold text-ink-3">
            <span>全部任务</span>
            <span className="font-mono tabular-nums">{allTopicIds.length}</span>
          </div>
          <div ref={listWrapRef} className="w-full">
            {allTopicIds.length === 0 ? (
              <p className="m-0 px-2 py-1 text-[12px] text-ink-3">暂无任务</p>
            ) : (
              <div
                className="relative w-full"
                style={{ height: `${listVirtualizer.getTotalSize()}px` }}
              >
                {listVirtualizer.getVirtualItems().map((vRow) => {
                  const tid = allTopicIds[vRow.index];
                  if (!tid) return null;
                  return (
                    <div
                      key={tid}
                      className="absolute top-0 left-0 w-full"
                      style={{
                        height: `${vRow.size}px`,
                        transform: `translateY(${vRow.start - listVirtualizer.options.scrollMargin}px)`,
                      }}
                    >
                      <TopicLeafRow
                        topicId={tid}
                        active={location.pathname === buildTopicPath(tid)}
                        onSelect={openTopic}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </section>
      </div>

      {/* 底部当前设备与退出登录 */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-t border-line px-3 py-2 text-[12px]">
        <span className="min-w-0 truncate text-ink-3" title={authMe?.device_id}>
          {authMe?.label || (authMe?.authenticated ? '已配对设备' : '本地直连')}
        </span>
        {onLogout ? (
          <button
            type="button"
            disabled={loggingOut}
            onClick={() => void handleLogoutClick()}
            className="v2-focus inline-flex min-h-7 shrink-0 cursor-pointer items-center gap-1 rounded-[7px] border-0 bg-transparent px-2 text-[12px] text-ink-2 transition-colors hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <LogOut className="size-3.5" />
            <span>退出</span>
          </button>
        ) : null}
      </div>
    </aside>
  );
}
