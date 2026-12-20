/**
 * 方案 A「静默舱」262px 瘦身左树：
 * 品牌与主题切换、⌘K 全库检索、一级导航、置顶区、专项/分组混排树（托管子话题默认折叠）、
 * 基于 @tanstack/react-virtual 的在手话题虚拟列表（单行 O(1) 窄订阅）。
 */
import * as React from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Bot,
  ChevronRight,
  Compass,
  Folder,
  Globe,
  List,
  Moon,
  Pin,
  Search,
  Settings,
  Sun,
} from 'lucide-react';
import { STATE_LOOK } from '@v2/shared';
import {
  useActiveRunIds,
  useConnMeta,
  useDeskTopicIds,
  usePendingQuestionIds,
  usePinnedTopicIds,
  useProject,
  useProjectIds,
  useProjectTopicIds,
  useShellUi,
  useStore,
  useTopic,
} from '@v2/store';
import { Badge, cn, IconButton, switchTheme } from '@v2/ui';
import { buildProjectPath, buildTopicPath } from '../routeTable';

const STATUS_DOT: Record<string, string> = {
  waiting: 'bg-warn',
  stopped: 'bg-err',
  stuck: 'bg-warn',
  result: 'bg-ok',
  running: 'bg-brand',
  queued: 'bg-ink-3',
  done: 'bg-ink-3',
  cancelled: 'bg-ink-3',
  idle: 'bg-line-strong',
};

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

interface NavRowProps {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
  badge?: number;
  badgeTone?: 'neutral' | 'brand' | 'ok' | 'warn' | 'err';
}

function NavRow({
  active,
  onClick,
  icon,
  label,
  badge,
  badgeTone = 'neutral',
}: NavRowProps): React.ReactElement {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'v2-focus flex min-h-8 w-full cursor-pointer items-center gap-2 rounded-[8px] border-0 px-2 py-1 text-left text-[13px] transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
        active
          ? 'bg-surface font-semibold text-ink shadow-hairline'
          : 'bg-transparent font-normal text-ink-2 hover:bg-hover hover:text-ink',
      )}
    >
      <span className="flex size-4 shrink-0 items-center justify-center text-ink-3">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {badge !== undefined && badge > 0 ? <Badge count={badge} tone={badgeTone} /> : null}
    </button>
  );
}

const TopicLeafRow = React.memo(function TopicLeafRow({
  topicId,
  active,
  compact,
  onSelect,
}: {
  topicId: string;
  active: boolean;
  compact?: boolean;
  onSelect: (topicId: string, title: string, num: number | null) => void;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  if (!topic) return null;
  const dotClass = STATUS_DOT[topic.tone] ?? 'bg-line-strong';
  const stateWord = STATE_LOOK[topic.tone]?.word ?? '空闲';

  return (
    <button
      type="button"
      onClick={() => onSelect(topic.id, topic.title, topic.number)}
      className={cn(
        'v2-focus flex w-full cursor-pointer items-center gap-2 rounded-[8px] border-0 px-2 text-left transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
        compact ? 'min-h-7 py-1 text-[12px]' : 'min-h-8 py-1 text-[13px]',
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
      <span className="min-w-0 flex-1 truncate">{topic.title || '未命名话题'}</span>
      {topic.unread ? (
        <span className="size-1.5 shrink-0 rounded-full bg-brand" aria-label="未读" />
      ) : null}
    </button>
  );
});

const ProjectTreeRow = React.memo(function ProjectTreeRow({
  projectId,
  currentPath,
  expanded,
  onToggle,
  onOpenProject,
  onOpenTopic,
}: {
  projectId: string;
  currentPath: string;
  expanded: boolean;
  onToggle: (projectId: string) => void;
  onOpenProject: (projectId: string, title: string) => void;
  onOpenTopic: (topicId: string, title: string, num: number | null) => void;
}): React.ReactElement | null {
  const project = useProject(projectId);
  const topicIds = useProjectTopicIds(projectId);
  if (!project) return null;

  const projectPath = buildProjectPath(project.id);
  const active = currentPath === projectPath;
  const isGroup = project.mode === 'group';
  const hasChildren = topicIds.length > 0;
  const initial = (project.title.trim()[0] ?? '专').toUpperCase();

  return (
    <div>
      <div className="flex items-center gap-0.5">
        <button
          type="button"
          aria-label={expanded ? '收起子话题' : '展开子话题'}
          aria-expanded={hasChildren ? expanded : undefined}
          disabled={!hasChildren}
          onClick={() => onToggle(project.id)}
          className={cn(
            'v2-focus flex size-6 shrink-0 items-center justify-center rounded-[6px] border-0 bg-transparent text-ink-3 transition-colors pointer-coarse:size-9',
            hasChildren ? 'cursor-pointer hover:bg-hover hover:text-ink' : 'opacity-25',
          )}
        >
          <ChevronRight
            className={cn(
              'size-3.5 transition-transform duration-(--v2-dur-color) ease-ui',
              expanded && 'rotate-90',
            )}
          />
        </button>
        <button
          type="button"
          onClick={() => onOpenProject(project.id, project.title)}
          className={cn(
            'v2-focus flex min-h-8 min-w-0 flex-1 cursor-pointer items-center gap-2 rounded-[8px] border-0 px-1.5 py-1 text-left text-[13px] transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
            active
              ? 'bg-surface font-semibold text-ink shadow-hairline'
              : 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink',
          )}
        >
          <span
            className={cn(
              'inline-flex size-[18px] shrink-0 items-center justify-center text-[11px] font-semibold',
              isGroup
                ? 'rounded-[5px] bg-inset text-ink-2'
                : 'rounded-full bg-brand-tint text-brand-ink',
            )}
          >
            {isGroup ? <Folder className="size-3" /> : initial}
          </span>
          <span className="min-w-0 flex-1 truncate">{project.title}</span>
          {project.pending_count > 0 ? (
            <Badge count={project.pending_count} tone="warn" />
          ) : project.lead_attention ? (
            <span className="size-2 shrink-0 rounded-full bg-warn" title={project.lead_attention} />
          ) : null}
        </button>
      </div>
      {expanded && hasChildren ? (
        <div className="mt-0.5 ml-4 flex flex-col gap-0.5 border-l border-line pl-2">
          {topicIds.map((tid) => (
            <TopicLeafRow
              key={tid}
              topicId={tid}
              active={currentPath === buildTopicPath(tid)}
              compact
              onSelect={onOpenTopic}
            />
          ))}
        </div>
      ) : null}
    </div>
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
  onNavigateDone?: () => void;
  className?: string;
}

export function LeftTree({ onNavigateDone, className }: LeftTreeProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const location = useLocation();
  const conn = useConnMeta();
  const ui = useShellUi();
  const pendingQuestions = usePendingQuestionIds();
  const activeRuns = useActiveRunIds();
  const pinnedIds = usePinnedTopicIds();
  const projectIds = useProjectIds();
  const deskTopicIds = useDeskTopicIds();
  const isCoarse = useIsCoarsePointer();

  const treeScrollRef = React.useRef<HTMLDivElement | null>(null);
  const aboveDeskRef = React.useRef<HTMLDivElement | null>(null);
  const deskListRef = React.useRef<HTMLDivElement | null>(null);
  const [scrollMargin, setScrollMargin] = React.useState(0);

  React.useLayoutEffect(() => {
    const syncMargin = (): void => {
      const container = treeScrollRef.current;
      const listEl = deskListRef.current;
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
    if (aboveDeskRef.current) ro.observe(aboveDeskRef.current);
    if (deskListRef.current) ro.observe(deskListRef.current);
    return () => ro.disconnect();
  }, [isCoarse, pinnedIds.length, projectIds.length, ui.expandedProjects]);

  const rowHeight = isCoarse ? 46 : 34;
  const deskVirtualizer = useVirtualizer({
    count: deskTopicIds.length,
    getScrollElement: () => treeScrollRef.current,
    estimateSize: () => rowHeight,
    scrollMargin,
    overscan: 8,
  });

  React.useEffect(() => {
    deskVirtualizer.measure();
  }, [deskVirtualizer, rowHeight]);

  const go = React.useCallback(
    (
      path: string,
      tab?: {
        id: string;
        title: string;
        kind: 'cockpit' | 'butler' | 'topic' | 'project' | 'browser' | 'settings' | 'other';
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
        title: title || (num ? `T${num}` : '话题'),
        kind: 'topic',
        preview: true,
        topicNumber: num,
      });
    },
    [go],
  );

  const openProject = React.useCallback(
    (projectId: string, title: string) => {
      go(buildProjectPath(projectId), {
        id: `project:${projectId}`,
        title: title || '专项',
        kind: 'project',
        preview: false,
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

  const connDot =
    conn.connState === 'live'
      ? 'bg-ok'
      : conn.connState === 'halted' || conn.connState === 'offline'
        ? 'bg-err'
        : conn.connState === 'grace'
          ? 'bg-brand'
          : 'bg-warn';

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
          onClick={() => go('/', { id: 'cockpit', title: '驾驶舱', kind: 'cockpit' })}
          className="v2-focus flex cursor-pointer items-center gap-2 rounded-[8px] border-0 bg-transparent px-1 py-0.5 text-[15px] font-semibold text-ink"
        >
          <span className="inline-flex size-6 items-center justify-center rounded-[7px] bg-brand text-[12px] font-semibold text-brand-fg">
            C
          </span>
          <span>Covey</span>
          <span className={cn('size-2 rounded-full', connDot)} title={`连接状态：${conn.connState}`} />
        </button>
        <IconButton
          label={ui.theme === 'dark' ? '切换浅色主题' : '切换深色主题'}
          size="sm"
          onClick={handleToggleTheme}
        >
          {ui.theme === 'dark' ? <Sun /> : <Moon />}
        </IconButton>
      </div>

      {/* ⌘K 全库检索入口 */}
      <div className="shrink-0 px-2.5 pb-2.5">
        <button
          type="button"
          onClick={() => store.setCommandPaletteOpen(true)}
          className="v2-focus flex h-8 w-full cursor-pointer items-center gap-2 rounded-[8px] border border-line-strong bg-surface px-2.5 text-[12px] text-ink-3 transition-colors hover:bg-hover hover:text-ink pointer-coarse:h-(--v2-hit)"
        >
          <Search className="size-3.5 shrink-0" />
          <span className="flex-1 text-left">搜索话题、专项或命令</span>
          <span className="rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-2">
            ⌘K
          </span>
        </button>
      </div>

      {/* 单滚动容器：统一承载一级导航、置顶、专项树与在手话题虚拟列表 */}
      <div ref={treeScrollRef} className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-2 pb-2">
        <div ref={aboveDeskRef} className="flex shrink-0 flex-col gap-3">
          <nav className="flex flex-col gap-0.5" aria-label="核心视图">
          <NavRow
            active={location.pathname === '/'}
            onClick={() => go('/', { id: 'cockpit', title: '驾驶舱', kind: 'cockpit' })}
            icon={<Compass className="size-4" />}
            label="驾驶舱"
            badge={pendingQuestions.length}
            badgeTone="warn"
          />
          <NavRow
            active={location.pathname === '/butler'}
            onClick={() => go('/butler', { id: 'butler', title: '管家', kind: 'butler' })}
            icon={<Bot className="size-4" />}
            label="管家"
            badge={activeRuns.length}
            badgeTone="brand"
          />
          <NavRow
            active={location.pathname === '/topics'}
            onClick={() => go('/topics', { id: 'topics', title: '全部话题', kind: 'other' })}
            icon={<List className="size-4" />}
            label="全部话题"
          />
        </nav>

        {/* 置顶区（空时不占空间） */}
        {pinnedIds.length > 0 ? (
          <section aria-label="置顶话题" className="flex flex-col gap-0.5">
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

        {/* 专项与分组树（托管子话题默认折叠） */}
        <section aria-label="专项与分组" className="flex flex-col gap-0.5">
          <div className="flex items-center justify-between px-2 pb-0.5 text-[11px] font-semibold text-ink-3">
            <span>专项与分组</span>
            <span className="font-mono tabular-nums">{projectIds.length}</span>
          </div>
          {projectIds.length === 0 ? (
            <p className="m-0 px-2 py-1 text-[12px] text-ink-3">暂无活跃专项</p>
          ) : (
            projectIds.map((pid) => (
              <ProjectTreeRow
                key={pid}
                projectId={pid}
                currentPath={location.pathname}
                expanded={Boolean(ui.expandedProjects[pid])}
                onToggle={(id) => store.toggleProjectExpanded(id)}
                onOpenProject={openProject}
                onOpenTopic={openTopic}
              />
            ))
          )}
        </section>
        </div>

        {/* 在手话题虚拟列表（共用外层单滚动容器，空态保留容器结构） */}
        <section aria-label="在手话题" className="flex shrink-0 flex-col">
          <div className="flex shrink-0 items-center justify-between px-2 pb-1 text-[11px] font-semibold text-ink-3">
            <span>在手话题</span>
            <span className="font-mono tabular-nums">{deskTopicIds.length}</span>
          </div>
          <div ref={deskListRef} className="w-full">
            {deskTopicIds.length === 0 ? (
              <p className="m-0 px-2 py-1 text-[12px] text-ink-3">暂无在手话题</p>
            ) : (
              <div
                className="relative w-full"
                style={{ height: `${deskVirtualizer.getTotalSize()}px` }}
              >
                {deskVirtualizer.getVirtualItems().map((vRow) => {
                  const tid = deskTopicIds[vRow.index];
                  if (!tid) return null;
                  return (
                    <div
                      key={tid}
                      className="absolute top-0 left-0 w-full"
                      style={{
                        height: `${vRow.size}px`,
                        transform: `translateY(${vRow.start - deskVirtualizer.options.scrollMargin}px)`,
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

      {/* 底部工具入口 */}
      <div className="flex shrink-0 items-center gap-1 border-t border-line px-2 py-2">
        <button
          type="button"
          onClick={() => go('/browser', { id: 'browser', title: '网页签', kind: 'browser' })}
          className={cn(
            'v2-focus flex min-h-8 flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-[8px] border-0 px-2 text-[12px] font-medium transition-colors pointer-coarse:min-h-(--v2-hit)',
            location.pathname === '/browser'
              ? 'bg-surface text-ink shadow-hairline'
              : 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink',
          )}
        >
          <Globe className="size-3.5" />
          <span>网页签</span>
        </button>
        <button
          type="button"
          onClick={() => go('/settings', { id: 'settings', title: '设置', kind: 'settings' })}
          className={cn(
            'v2-focus flex min-h-8 flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-[8px] border-0 px-2 text-[12px] font-medium transition-colors pointer-coarse:min-h-(--v2-hit)',
            location.pathname.startsWith('/settings')
              ? 'bg-surface text-ink shadow-hairline'
              : 'bg-transparent text-ink-2 hover:bg-hover hover:text-ink',
          )}
        >
          <Settings className="size-3.5" />
          <span>设置</span>
        </button>
      </div>
    </aside>
  );
}
