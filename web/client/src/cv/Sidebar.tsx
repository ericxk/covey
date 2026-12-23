/** 电脑的侧栏（从 Shell.tsx 搬出来，T1171）：新话题、大厅、看板、周期任务、设置几个入口，专项分组和话题行、搜索、同步点，以及收起的窄条。 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronRight, ChevronsDownUp, ChevronsUpDown, ExternalLink, EyeOff, Filter, FolderKanban, Gauge, Globe, LayoutDashboard, MoreHorizontal, PanelLeftClose, PanelLeftOpen, Pin, Plus, RotateCcw, RotateCw, Search, Settings, X } from 'lucide-react';
import { toast } from 'sonner';
import { Menu, MenuContent, MenuGroup, MenuItem, MenuLabel, MenuRadioGroup, MenuRadioItem, MenuSeparator, MenuTrigger } from '@/components/ui/menu';
import { GlideMenu } from '@/components/ui/motion';
import { RouteCloseGuard } from '@/components/ui/portal';
import type { BrowserControl, SnapshotProject, SnapshotResponse, SnapshotTopic, TopicCatalogRow } from '@shared/api.interface';
import { compactSearchText, searchTerms, termMatchQuality, type SearchTerm } from '@shared/search';
import { cachedOverlaySnapshot, hoverPrefetch, hoverProject, newOpId, projectMapOf, SNAPSHOT_KEY, topicMapOf, useCatalogStore, useQuota, useRawSnapshot, useSettings, useSnapshotLive, useSnapshotOps, useTidy } from '@client/src/hooks/use-workbench';
import { matchCatalogTopics } from '@client/src/data/catalogData';
import { useTopicIndexStore } from '@client/src/lib/topicIndex';
import { rememberTopicHint } from './archiveFetchState';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { getMergedBrowserSession, useBrowserNeedHumanSig, useBrowserTopicControl } from '@client/src/hooks/use-browser';
import { usePreserveScrollOnSwitch, VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { intentProps, navigateViaShell, useNavOn } from '@client/src/lib/navIntent';
import { isEditableElement, isInModalOverlay, isMacPlatform, isSettingsPath, isShortcutBlockedByIme, makeWorkTab } from './workTabs';
import { focusedPaneOf, getPaneLayout, markPendingPreview, openBrowserTabBeside, openWorkTabPermanent, paneTargetPath, parsePaneTarget, rootSplitDirOf, setPendingHtmlDrag, setSplitDrag, shouldAutoMiniSideForSplit, usePaneLayout, useSplitViewport, visiblePanesOf } from './splitLayout';
import { topicIndex } from './look.gen';
import { computeGlobalNoteRailLayout } from './noteModel';
import { useGlobalNoteRailState } from './noteStore';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { ageMs, shortWhen } from './format';
import { pref, setPref, toneWord, topicNumberOf, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { setCollapsed, useCollapsed } from './store';
import { openQuickSwitch } from './QuickSwitch';
import { pluginsSupported } from './plugins';
import {
  SIDEBAR_APPS_CAP,
  bubbleHiddenBadge,
  collectWorkbenchApps,
  moveWorkbenchAppOrder,
  orderWorkbenchApps,
  parseAppRoute,
  partitionWorkbenchApps,
  resetWorkbenchAppsOrder,
  resolveAppBadge,
  saveWorkbenchAppsOrder,
  setWorkbenchAppsMoreOpen,
  setWorkbenchAppsSectionOpen,
  useWorkbenchAppsPrefs,
  type WorkbenchAppItem,
} from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import { buildSearchPageUrl, olderInScope, topicInScope, type QuickScope } from './quickSwitch';
import { ThemeToggle } from './ThemeToggle';
import brandMark from './brand/covey.svg';
import { haltWords, isHalted } from './projectData';
import { PaneHandle } from './PaneHandle';
import { TidyButton } from './Tidy';
import { useHeld } from './sideHold';
import { applySideStoppedRetire, selectMiniHotTopics, selectSideWaitingTopics, sideView, waitingShown, type SideProject } from './sideTree';
import { clearHoldStill, holdStill, useFlip } from './flip';
import { SIDE_PANE } from './panes';
import { selectQuotaCapsule } from './quotaSelectors';
import {
  isLeadTopic,
  openQuestionKeys,
  selectProjectStatus,
  selectRoleActivity,
  selectTopicView,
} from './topicSelectors';
import { getSearchIndex, matchSidebarProject, matchSidebarTopicTier } from './searchIndex';
import { canDo } from './webOps';
import { PinButton, usePinTopic } from './PinBits';
import { SideMenu, onButlerMenu, onProjectMenu, onRowMenu, stopRename, stopRenameIf, useRenaming, useSideMenuOpen } from './SideMenu';
import { projectActionFlags, useActionCaps, type ActionCaps } from './actions';
import {
  moveTopicToProject,
  ProjectRenameInput,
  RenameInput,
} from './TitleEdit';
import {
  applySavedOrder,
  clearTopicOrders,
  DEFAULT_SIDE_TOPIC_SORT,
  reorderKeys,
  resolveProjectDropEdge,
  savePinOrder,
  saveProjectOrder,
  saveTopicOrder,
  saveTopicSort,
  SIDE_TOPIC_SORT_OPTIONS,
  sideTopicSortOption,
  sortSideTopics,
  topicDropMode,
  useSideOrder,
  useSideTopicSort,
  type DropEdge,
  type SideDragItem,
  type SideTopicSort,
  type SideTopicSortOption,
} from './sidePrefs';
import { isPinned, pinsShown } from '@client/src/data/topicPins';
import { settingsTo } from './pathsDevices';
import { useHere, usePending, pendingWords, useUpgradeMark, onBoard, onHall, onActivity, ActivityIcon } from './shellNav';
import {
  activeStoppedKeys,
  countScopeLive,
  createRetainController,
  GROUP_EXPAND_STEP,
  isLiveTopic,
  markStoppedTopicSeen,
  nextExtraOnRevealCalm,
  quickRerunAction,
  selectGroupTopics,
  SIDEBAR_FLIP_SELECTOR,
  stoppedFailureSig,
  useStoppedSeenMap,
  type RetainController,
} from './sideGroupTopics';
import { sendOp } from './sendOp';
import { byMember, groupCount, groupTo, starterWords, topicAllows, type SideGroup } from './groups';
import { useIsWide } from '@client/src/hooks/use-breakpoint';

interface FoldSignal {
  seq: number;
  open: boolean;
}

interface ScopeMeta {
  scope: QuickScope;
  label: string;
  avatar?: string;
}

/** 仅含原始值，稳定传给 TopicRow，避免列表数组换引用击穿 React.memo */
type TopicZoneInfo = {
  zone: 'pinned' | 'project' | 'loose';
  projectKey?: string;
  draggable: boolean;
};

type SideDropTarget = {
  kind: 'project' | 'project-into' | 'topic' | 'pinzone' | 'loosezone';
  key: string;
  zone?: 'pinned' | 'project' | 'loose';
  edge?: DropEdge;
};

/** 高频拖拽状态单独存外部 store：行只订阅自己的原始字符串类名（'' / dragging / drag-before / drag-after / drag-into），
 *  鼠标滑过一行时只有 1–2 个受影响的行重渲染，避免击穿整栏数百条 TopicRow 的 React.memo */
interface DragStoreSnapshot {
  item: SideDragItem | null;
  topic: SnapshotTopic | null;
  over: SideDropTarget | null;
}
let dragSnap: DragStoreSnapshot = { item: null, topic: null, over: null };
const dragListeners = new Set<() => void>();
const emitDrag = (): void => dragListeners.forEach((l: () => void) => l());
const subscribeDrag = (cb: () => void): (() => void) => {
  dragListeners.add(cb);
  return () => dragListeners.delete(cb);
};
function setDragSnap(next: DragStoreSnapshot): void {
  if (
    dragSnap.item === next.item
    && dragSnap.topic === next.topic
    && dragSnap.over?.kind === next.over?.kind
    && dragSnap.over?.key === next.over?.key
    && dragSnap.over?.zone === next.over?.zone
    && dragSnap.over?.edge === next.over?.edge
  ) return;
  dragSnap = next;
  emitDrag();
}

function useTopicDragCls(key: string, zone: TopicZoneInfo['zone'] | undefined): string {
  return useSyncExternalStore(subscribeDrag, () => {
    if (!zone) return '';
    const isDragging: boolean = dragSnap.item?.kind === 'topic' && dragSnap.item.key === key && dragSnap.item.zone === zone;
    const isOver: boolean = dragSnap.over?.kind === 'topic' && dragSnap.over.key === key && dragSnap.over.zone === zone;
    return `${isDragging ? ' dragging' : ''}${isOver && dragSnap.over?.edge ? ` drag-${dragSnap.over.edge}` : ''}`;
  });
}

function useProjectDragCls(key: string): string {
  return useSyncExternalStore(subscribeDrag, () => {
    const isDragging: boolean = dragSnap.item?.kind === 'project' && dragSnap.item.key === key;
    if (dragSnap.over?.kind === 'project-into' && dragSnap.over.key === key) return `${isDragging ? ' dragging' : ''} drag-into`;
    const isOver: boolean = dragSnap.over?.kind === 'project' && dragSnap.over.key === key;
    return `${isDragging ? ' dragging' : ''}${isOver && dragSnap.over?.edge ? ` drag-${dragSnap.over.edge}` : ''}`;
  });
}

function useZoneDropState(): { kind: SideDragItem['kind'] | null; topic: SnapshotTopic | null; overKind: SideDropTarget['kind'] | null } {
  const sig: string = useSyncExternalStore(subscribeDrag, () => `${dragSnap.item?.kind ?? ''}|${dragSnap.topic?.key ?? ''}|${dragSnap.topic?.project_key ?? ''}|${dragSnap.over?.kind ?? ''}`);
  return useMemo(
    () => ({ kind: dragSnap.item?.kind ?? null, topic: dragSnap.topic, overKind: dragSnap.over?.kind ?? null }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sig],
  );
}

/** 稳定动作集合：通过 ref 委托给最新状态，整个 Sidebar 生命周期引用不变，零 Context 击穿 */
interface SideDragActions {
  getItem: () => SideDragItem | null;
  getTopic: () => SnapshotTopic | null;
  canMoveTopic: () => boolean;
  canMoveFromSource: (src: SnapshotTopic | null) => boolean;
  canDropIntoProject: (projectKey: string) => boolean;
  canReorderProject: () => boolean;
  resolveProjectEdge: (targetKey: string, clientY: number, headerRect: { top: number; height: number }) => DropEdge | null;
  begin: (item: SideDragItem, topic?: SnapshotTopic | null) => void;
  hover: (target: SideDropTarget | null) => void;
  end: () => void;
  dropOnProject: (targetKey: string, edge: DropEdge) => void;
  dropTopicIntoProject: (targetProject: SnapshotProject) => boolean;
  dropOnTopic: (targetTopic: SnapshotTopic, targetZone: TopicZoneInfo, edge: DropEdge) => void;
  dropOnPinZone: () => void;
  dropOnLooseZone: () => void;
}

const SideDragCtx = createContext<SideDragActions | null>(null);
const TopicZoneCtx = createContext<TopicZoneInfo | null>(null);
const SideScrollerCtx = createContext<React.RefObject<HTMLDivElement | null> | null>(null);
const EMPTY_SIDE_CAPS: ActionCaps = {
  canPin: false,
  canRename: false,
  canProjectRename: false,
  canProjectAvatar: false,
  canMove: false,
  canLaunch: false,
  canProjectNew: false,
};
const SideCapsCtx = createContext<ActionCaps>(EMPTY_SIDE_CAPS);

interface ProjectExpandMemo {
  extraShown: number;
  revealCalm: boolean;
  foldSeq: number;
  topicSort: SideTopicSort;
  activeOnly: boolean;
}
/** 历史专项等虚拟列表项滚出视口再滚回时保留组内展开条数与显隐态，切排序或全部折叠时按序失效 */
const projectExpandMemo = new Map<string, ProjectExpandMemo>();

const SIDE_TOPIC_VIRTUAL_MIN = 30;
const SIDE_HISTORY_VIRTUAL_MIN = 16;

const calcEdge = (e: React.DragEvent): DropEdge => {
  const r: DOMRect = e.currentTarget.getBoundingClientRect();
  return e.clientY < r.top + r.height / 2 ? 'before' : 'after';
};

/** 只在精确指针设备（鼠标/触控板）启用侧栏拖拽，触屏保持流畅滚动，归属调整走菜单 */
const isFinePointer = (): boolean =>
  typeof window === 'undefined' || !window.matchMedia || window.matchMedia('(pointer: fine)').matches;

/** 侧栏话题行右下角画状态点的状态：要你处理、告诉你一声和在做的（含排队）；做完、空闲、已停止不画（灰点不带信息） */
const LOUD: ReadonlySet<ToneKey> = new Set<ToneKey>(['waiting', 'stopped', 'stuck', 'result', 'running', 'queued']);

/** 话题左侧标识：固定 12px 状态轨 + 同源 12 色降饱和轻彩 T 号胶囊，全宽与收起窄条均展示 */
const TopicLogo: React.FC<{ n: number | null; tone: ToneKey; mini?: boolean }> = ({ n, tone, mini = false }) => (
  <span className={`a-tlogo${mini ? ' is-mini' : ''}`}>
    <span className="a-st-rail" aria-hidden="true">
      {LOUD.has(tone) ? <Dot tone={tone} /> : null}
    </span>
    <TopicBadge number={n} />
  </span>
);

/** 和全宽话题状态轨与轻彩 T 号胶囊一样宽的空位：「还有 N 个」的字和上面的标题对齐 */
const LogoSpace: React.FC = () => (
  <span className="a-tlogo a-tspace" aria-hidden="true">
    <span className="a-st-rail" />
    <span className="a-tbadge" />
  </span>
);

const onNew = (p: string): boolean => p === '/new';

const onSettingsPage = (p: string): boolean => p.startsWith('/settings');

/* 侧栏的一级导航（看板、管家、设置） */
const SideNew: React.FC<{ mini: boolean }> = ({ mini }) => {
  const on: boolean = useHere(onNew);
  return (
    <Link to="/new" data-glide-row="" className={`row a-nav ${on ? 'on' : ''}`} title="新话题" {...intentProps('/new')}>
      <Plus className="ic" />
      {mini ? null : <span className="t">新话题</span>}
    </Link>
  );
};

const SideHall: React.FC<{ mini: boolean; butlerTopic?: SnapshotTopic; qKeys: ReadonlySet<string>; snapLive: boolean; launchOn?: boolean }> = ({
  mini,
  butlerTopic,
  qKeys,
  snapLive,
  launchOn = false,
}) => {
  const on: boolean = useHere(onHall);
  const role = selectRoleActivity(butlerTopic, { qKeys, live: snapLive });
  const ip = intentProps('/butler');
  const tab = { type: 'butler' as const, key: 'butler' };
  return (
    <div className="a-nav-wrap">
      <Link
        to="/butler"
        data-glide-row=""
        className={`row a-nav a-nav-butler ${on ? 'on' : ''}`}
        title="管家"
        data-testid="nav-butler"
        {...ip}
        onClick={(e: React.MouseEvent) => {
          markPendingPreview(tab);
          ip.onClick(e);
        }}
        onDoubleClick={() => {
          openWorkTabPermanent(tab);
        }}
      >
        <span className="a-project-avatar a-nav-av">
          <RoleAvatar name="butler" size={mini ? 20 : 18} />
          {role.live ? <i className={`tone-${role.tone}`} /> : null}
        </span>
        {mini ? null : (
          <>
            <span className="t">管家</span>
            {role.live ? <span className="a-nav-meta">{role.word}</span> : null}
          </>
        )}
      </Link>
      {!mini && launchOn ? (
        <Link
          to="/new"
          className="a-addb a-nav-new"
          aria-label="在管家下开新话题"
          title="在管家下开新话题"
          data-testid="side-hall-new-btn"
          {...intentProps('/new')}
        >
          <Plus aria-hidden="true" />
        </Link>
      ) : null}
    </div>
  );
};

const SideActivity: React.FC<{ mini: boolean; unread: number }> = ({ mini, unread }) => {
  const on: boolean = useHere(onActivity);
  const ip = intentProps('/activity');
  const tab = { type: 'activity' as const, key: 'activity' };
  const label: string = unread > 99 ? '99+' : unread > 0 ? String(unread) : '';
  return (
    <Link
      to="/activity"
      data-glide-row=""
      className={`row a-nav a-nav-activity${on ? ' on' : ''}`}
      title={unread > 0 ? `全部动态（${unread} 条未读）` : '全部动态'}
      data-testid="nav-activity"
      {...ip}
      onClick={(e: React.MouseEvent) => {
        markPendingPreview(tab);
        ip.onClick(e);
      }}
      onDoubleClick={() => {
        openWorkTabPermanent(tab);
      }}
    >
      <ActivityIcon className="ic" aria-hidden="true" />
      {mini ? (
        unread > 0 ? <i className="a-act-mini-dot" aria-label={`${unread} 条未读`} /> : null
      ) : (
        <>
          <span className="t">全部动态</span>
          {label ? (
            <span className="a-act-num short" data-testid="nav-activity-unread" aria-label={`${unread} 条未读`}>
              {label}
            </span>
          ) : null}
        </>
      )}
    </Link>
  );
};

const SideBoard: React.FC<{ mini: boolean; act: number; running: number }> = ({ mini, act, running }) => {
  const on: boolean = useHere(onBoard);
  return (
    <Link to="/" data-glide-row="" className={`row a-nav ${on ? 'on' : ''}`} title="看板" {...intentProps('/')}>
      <LayoutDashboard className="ic" />
      {mini ? null : (
        <>
          <span className="t">看板</span>
          <span className="r">
            {act ? <em className="a-badge wait" title="要你处理（等你、停住了、可能卡住）">{act} 件</em> : null}
            {running ? <em className="a-badge run">{running} 在做</em> : null}
          </span>
        </>
      )}
    </Link>
  );
};

/** 桌面侧栏「应用」折叠区（样张 A）：默认最多露前 3 个，第 4 个起折进「更多应用」并冒泡最高级角标，选中隐藏项自动展开 */
const SideApps: React.FC<{ mini: boolean }> = ({ mini }) => {
  const loc = useLocation();
  const ops = useSettings().data?.data?.ops;
  const supported: boolean = pluginsSupported(ops);
  const idx = usePluginsIndex(supported, 'ambient');
  const prefs = useWorkbenchAppsPrefs();
  const [arranging, setArranging] = useState<boolean>(false);

  const rawApps: WorkbenchAppItem[] = useMemo(
    () => (supported ? collectWorkbenchApps(idx.data?.data) : []),
    [supported, idx.data?.data],
  );
  const ordered: WorkbenchAppItem[] = useMemo(
    () => orderWorkbenchApps(rawApps, prefs.order),
    [rawApps, prefs.order],
  );
  const activeKey: string = parseAppRoute(loc.pathname)?.key ?? '';
  const part = useMemo(
    () => partitionWorkbenchApps(ordered, activeKey, prefs.moreOpen || arranging, SIDEBAR_APPS_CAP),
    [ordered, activeKey, prefs.moreOpen, arranging],
  );
  const sectionBubble = useMemo(() => {
    if (prefs.sectionOpen) return null;
    return bubbleHiddenBadge(ordered);
  }, [ordered, prefs.sectionOpen]);

  useEffect(() => {
    if (ordered.length <= 1 && arranging) setArranging(false);
  }, [ordered.length, arranging]);

  if (!ordered.length) return null;

  const orderedKeys: string[] = ordered.map((a: WorkbenchAppItem) => a.key);

  const renderBadge = (app: WorkbenchAppItem): React.ReactNode => {
    const resolved = resolveAppBadge(app);
    if (resolved) {
      if (resolved.kind === 'count') {
        return (
          <span className={`side-app-badge tone-${resolved.tone}`} data-testid={`side-app-badge-${app.pluginId}-${app.entryId}`}>
            {resolved.text}
          </span>
        );
      }
      return (
        <span
          className={`side-app-dot tone-${resolved.tone}`}
          data-testid={`side-app-dot-${app.pluginId}-${app.entryId}`}
          aria-hidden="true"
        />
      );
    }
    if (app.attention) {
      return (
        <span
          className="side-app-dot tone-wait"
          data-testid={`side-app-dot-${app.pluginId}-${app.entryId}`}
          aria-hidden="true"
        />
      );
    }
    return null;
  };

  if (mini) {
    return (
      <div className="side-apps-mini" aria-label="已装应用" data-testid="side-apps-mini">
        {part.top.map((app: WorkbenchAppItem) => {
          const isOn: boolean = activeKey === app.key;
          const hasDot: boolean = Boolean(app.badge?.text || app.badge?.tone || app.attention);
          const tone = app.badge?.tone ?? (app.attention ? 'wait' : 'neutral');
          if (app.template === 'external_link' && app.externalUrl) {
            return (
              <a
                key={app.key}
                href={app.externalUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="row a-nav side-app-row"
            data-glide-row=""
                title={`${app.title}（新标签打开）`}
                aria-label={app.title}
                data-testid={`side-app-${app.pluginId}-${app.entryId}`}
              >
                <WorkbenchIcon name={app.icon} className="ic" />
                {hasDot ? <span className={`side-app-dot tone-${tone}`} aria-hidden="true" /> : null}
              </a>
            );
          }
          const tab = { type: 'app' as const, key: app.key };
          const ip = intentProps(app.route);
          return (
            <Link
              key={app.key}
              to={app.route}
              className={`row a-nav side-app-row${isOn ? ' on' : ''}`}
            data-glide-row=""
              title={app.title}
              aria-label={app.title}
              data-testid={`side-app-${app.pluginId}-${app.entryId}`}
              {...ip}
              onClick={(e: React.MouseEvent) => {
                markPendingPreview(tab);
                ip.onClick(e);
              }}
              onDoubleClick={() => openWorkTabPermanent(tab)}
            >
              <WorkbenchIcon name={app.icon} className="ic" />
              {hasDot ? <span className={`side-app-dot tone-${tone}`} aria-hidden="true" /> : null}
            </Link>
          );
        })}
      </div>
    );
  }

  const renderAppRow = (app: WorkbenchAppItem, idxInAll: number): React.ReactNode => {
    const isOn: boolean = activeKey === app.key;
    const isExt: boolean = app.template === 'external_link' && Boolean(app.externalUrl);
    const tab = { type: 'app' as const, key: app.key };
    const ip = intentProps(app.route);
    return (
      <div className="side-app-wrap" key={app.key}>
        {isExt && app.externalUrl ? (
          <a
            href={app.externalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="row a-nav side-app-row"
            data-glide-row=""
            title={`${app.title}（新标签打开）`}
            data-testid={`side-app-${app.pluginId}-${app.entryId}`}
          >
            <WorkbenchIcon name={app.icon} className="ic" />
            <span className="t">{app.shortTitle}</span>
            {renderBadge(app)}
            <ExternalLink className="side-app-ext" aria-hidden="true" />
          </a>
        ) : (
          <Link
            to={app.route}
            className={`row a-nav side-app-row${isOn ? ' on' : ''}`}
            data-glide-row=""
            title={app.title}
            data-testid={`side-app-${app.pluginId}-${app.entryId}`}
            {...ip}
            onClick={(e: React.MouseEvent) => {
              markPendingPreview(tab);
              ip.onClick(e);
            }}
            onDoubleClick={() => openWorkTabPermanent(tab)}
          >
            <WorkbenchIcon name={app.icon} className="ic" />
            <span className="t">{app.shortTitle}</span>
            {renderBadge(app)}
          </Link>
        )}
        {arranging ? (
          <span className="side-app-order-btns" aria-label={`调整 ${app.shortTitle} 顺序`}>
            <button
              type="button"
              className="side-app-ord"
              disabled={idxInAll <= 0}
              aria-label={`上移 ${app.shortTitle}`}
              onClick={() => saveWorkbenchAppsOrder(moveWorkbenchAppOrder(orderedKeys, app.key, 'up'))}
            >
              <ArrowUp aria-hidden="true" />
            </button>
            <button
              type="button"
              className="side-app-ord"
              disabled={idxInAll >= ordered.length - 1}
              aria-label={`下移 ${app.shortTitle}`}
              onClick={() => saveWorkbenchAppsOrder(moveWorkbenchAppOrder(orderedKeys, app.key, 'down'))}
            >
              <ArrowDown aria-hidden="true" />
            </button>
          </span>
        ) : null}
      </div>
    );
  };

  return (
    <section className="side-apps" aria-label="已装应用" data-testid="side-apps">
      <div className="side-apps-hd">
        <button
          type="button"
          className="side-apps-toggle"
          aria-expanded={prefs.sectionOpen}
          data-testid="side-apps-section-toggle"
          onClick={() => setWorkbenchAppsSectionOpen(!prefs.sectionOpen)}
        >
          <ChevronRight className={`side-apps-chev${prefs.sectionOpen ? ' open' : ''}`} aria-hidden="true" />
          <span>应用 · {ordered.length}</span>
          {sectionBubble ? (
            <span
              className={`side-apps-bubble tone-${sectionBubble.tone}`}
              title={sectionBubble.summary}
              aria-label={sectionBubble.summary}
            />
          ) : null}
        </button>
        {prefs.sectionOpen && ordered.length > 1 ? (
          <button
            type="button"
            className={`side-apps-act${arranging ? ' on' : ''}`}
            data-testid="side-apps-arrange-btn"
            onClick={() => setArranging((v: boolean) => !v)}
          >
            {arranging ? '好了' : '排序'}
          </button>
        ) : null}
      </div>

      {prefs.sectionOpen ? (
        <>
          {part.top.map((app: WorkbenchAppItem, i: number) => renderAppRow(app, i))}
          {part.hidden.length > 0 ? (
            <>
              <button
                type="button"
                className="row a-nav side-apps-more"
                data-glide-row=""
                aria-expanded={part.effectiveMoreOpen}
                data-testid="side-apps-more"
                onClick={() => setWorkbenchAppsMoreOpen(!part.effectiveMoreOpen)}
              >
                <ChevronRight className={`side-apps-chev${part.effectiveMoreOpen ? ' open' : ''}`} aria-hidden="true" />
                <span className="t">
                  {part.effectiveMoreOpen ? '收起更多应用' : `更多应用 · ${part.hidden.length}`}
                </span>
                {!part.effectiveMoreOpen && part.bubbledBadge ? (
                  <span
                    className={`side-apps-bubble tone-${part.bubbledBadge.tone}`}
                    data-testid="side-apps-bubble"
                    title={part.bubbledBadge.summary}
                    aria-label={part.bubbledBadge.summary}
                  />
                ) : null}
              </button>
              {part.effectiveMoreOpen ? (
                <div className="side-apps-hidden" data-testid="side-apps-hidden">
                  {part.hidden.map((app: WorkbenchAppItem, i: number) => renderAppRow(app, part.top.length + i))}
                </div>
              ) : null}
            </>
          ) : null}
          {arranging && prefs.order.length > 0 ? (
            <div className="side-apps-arrange-foot">
              <span>仅保存在当前浏览器</span>
              <button type="button" className="side-apps-act" onClick={() => resetWorkbenchAppsOrder()}>
                恢复默认
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
};

const SideSettings: React.FC<{ mini: boolean; href: string; pending: number; words: string; upMark: string }> = ({ mini, href, pending, words, upMark }) => {
  const on: boolean = useHere(onSettingsPage);
  return (
    <Link to={href} className={`sidelink${on ? ' on' : ''}`}
      {...intentProps(href)}
      title={['设置', words, mini && upMark ? upMark : ''].filter(Boolean).join(' · ')} aria-label="设置" data-testid="nav-settings">
      <Settings />
      {mini ? null : <span>设置</span>}
      {pending && !mini ? <em className="a-badge wait" title={words} data-testid="settings-pending">{pending}</em> : null}
      {pending && mini ? <i className="mem-dot" aria-label={words} data-testid="settings-pending" /> : null}
      {mini && upMark ? <i className="up-dot" aria-label={upMark} /> : null}
    </Link>
  );
};

/** 侧栏里一个话题：一行一条。最近话题能有几百行、快照两秒一刷：没变的话题（快照里同一个对象）不重画 */
/** 1 小时内的条目独立订阅分钟时钟，避免外层每分钟刷新击穿全部 TopicRow 的 React.memo */
const RECENT_TIME_WINDOW_SEC = 3600;
const EMPTY_TOPICS: readonly SnapshotTopic[] = [];
const EMPTY_TOPICS_MUT: SnapshotTopic[] = [];
const EMPTY_SIDE_PROJECTS: SideProject[] = [];
const EMPTY_STRING_SET: ReadonlySet<string> = new Set<string>();
const EMPTY_KEY_SET_MAP: ReadonlyMap<string, ReadonlySet<string>> = new Map<string, ReadonlySet<string>>();
const EMPTY_RETAINED_GROUPS = {
  byProject: EMPTY_KEY_SET_MAP,
  byChat: EMPTY_KEY_SET_MAP,
  butler: undefined as ReadonlySet<string> | undefined,
};
const NOOP = (): void => undefined;

/** 侧栏 FLIP 专属静默作用域，与看板隔离，避免操作侧栏波及同屏看板动画 */
const SIDEBAR_FLIP_SCOPE = 'sidebar';
/** 用户在侧栏内点击筛选、折叠、展开/收起按钮后静默侧栏 FLIP 的时长（ms） */
const SIDEBAR_CLICK_STILL_MS = 500;

function activeTopicKeyOf(pathname: string): string {
  const m: RegExpExecArray | null = /^\/topics\/([^/]+)$/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

function activeProjectKeyOf(pathname: string): string {
  const m: RegExpExecArray | null = /^\/projects\/([^/]+)(?:\/|$)/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

function activeGroupKeyOf(pathname: string, search: string): string {
  if (pathname !== '/topics' || !search) return '';
  return new URLSearchParams(search).get('group') ?? '';
}

const RecentRelTime = React.memo(function RecentRelTime({ at }: { at: number }) {
  const now: number = useTick(60000);
  return <span className="a-tmeta">{shortWhen(at, now)}</span>;
});

const RelTime = React.memo(function RelTime({ at }: { at: number }) {
  if (Math.abs(Date.now() / 1000 - at) < RECENT_TIME_WINDOW_SEC) {
    return <RecentRelTime at={at} />;
  }
  return <span className="a-tmeta">{shortWhen(at)}</span>;
});

/** 侧栏话题行小地球按钮：仅在有活跃网页会话时挂载，使用外壳全局导航避免向每条 TopicRow 注入 useNavigate 击穿 React.memo */
const TopicBrowserGlobe = React.memo(function TopicBrowserGlobe({
  topicKey,
  topicNumber,
  name,
  control,
}: {
  topicKey: string;
  topicNumber: number | null;
  name: string;
  control: BrowserControl;
}) {
  const globeCls: string = `a-globe is-${control.replace('_', '-')}`;
  const globeTitle: string = control === 'need_human'
    ? '网页签等你接手 · 点击直达'
    : control === 'agent'
      ? '正在操作网页 · 点击查看'
      : control === 'human'
        ? '你正在操作网页 · 点击直达'
        : '打开该话题的内置网页签';
  const globeIdx: number = topicIndex(topicNumber);
  const globeStyle: React.CSSProperties = {
    '--bt-globe-bg': `var(--ui-tid-${globeIdx}-bg)`,
    '--bt-globe-fg': `var(--ui-tid-${globeIdx}-fg)`,
  } as React.CSSProperties;
  const openTopicBrowser = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.preventDefault();
    e.stopPropagation();
    const prevPath: string = paneTargetPath(focusedPaneOf(getPaneLayout()).target);
    const session = getMergedBrowserSession(topicKey);
    const next = openBrowserTabBeside(
      makeWorkTab('browser', topicKey, {
        title: session?.title || undefined,
        browser: {
          url: session?.url ?? '',
          controlMode: control === 'agent' ? 'cua' : 'human',
          boundTopicKey: topicKey,
          control,
        },
      }),
    );
    const nextPath: string = paneTargetPath(focusedPaneOf(next).target);
    navigateViaShell(nextPath, prevPath === nextPath ? { replace: true } : undefined);
  };
  return (
    <button
      type="button"
      className={globeCls}
      style={globeStyle}
      aria-label={`${name} ${globeTitle}`}
      title={globeTitle}
      data-testid={`side-topic-browser-${topicKey}`}
      data-browser-control={control}
      onClick={openTopicBrowser}
    >
      <Globe size={13} aria-hidden="true" />
    </button>
  );
});

/** pin：行尾悬停（或键盘停到）露出图钉，置顶、取消置顶（v59，PinBits.tsx）；bright：置顶/等你区里的行，静着、做完的也不发灰；calm：已读完结话题微弱退让 */
const TopicRow = React.memo(function TopicRow({ t, active: here, stopped, retiredStopped, waiting, mini, pin, bright, calm, rowRef, dataIndex }: {
  t: SnapshotTopic; active: boolean; stopped?: boolean; retiredStopped?: boolean; waiting?: boolean; mini?: boolean; pin?: boolean; bright?: boolean; calm?: boolean;
  rowRef?: RowProps['ref']; dataIndex?: number;
}) {
  const qc = useQueryClient();
  const [rerunning, setRerunning] = useState<boolean>(false);
  const v = selectTopicView(t);
  const rawBrowserControl = useBrowserTopicControl(t.key);
  const browserControl = topicAllows(t, 'browser_op') ? rawBrowserControl : null;
  const baseTn: ToneKey = waiting ? 'waiting' : stopped ? 'stopped' : v.tone;
  const tn: ToneKey = browserControl === 'need_human' && baseTn !== 'waiting' && baseTn !== 'stopped' ? 'waiting' : baseTn;
  const unread: boolean = !stopped && v.unreadResult;
  const rerun = stopped && !mini ? quickRerunAction(t) : null;
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const rowTitle: string = retiredStopped ? `${name}（停住了 · 已退入普通区，可快捷重跑）` : name;
  const to: string = `/topics/${encodeURIComponent(t.key)}`;
  // 按下就亮（lib/navIntent.ts）：不等话题页画完
  const active: boolean = useNavOn((p: string) => p === to, here ? to : '');
  // 右键与行尾更多菜单（SideMenu.tsx）：从 Sidebar 顶层统一读取权限上下文，消除每行新建 6 个 QueryObserver
  const sideCaps: ActionCaps = useContext(SideCapsCtx);
  const menuOn: boolean = (sideCaps.canRename || sideCaps.canPin || sideCaps.canMove) && !mini && t.kind === 'topic';
  const pinned: boolean = isPinned(t);
  const zoneInfo: TopicZoneInfo | null = useContext(TopicZoneCtx);
  const drag: SideDragActions | null = useContext(SideDragCtx);
  const rid: string = `${zoneInfo?.zone ?? (waiting ? 'wait' : 'plain')}:${zoneInfo?.projectKey ?? ''}:${t.key}`;
  const editing: boolean = useRenaming(rid);
  const moreOpen: boolean = useSideMenuOpen(rid);
  const dragCls: string = useTopicDragCls(t.key, zoneInfo?.zone);
  useEffect(() => (editing ? () => stopRenameIf(rid) : undefined), [editing, rid]);
  if (editing && !mini) {
    return (
      <div ref={rowRef} data-index={dataIndex} className="a-tpw a-tp-editing">
        <div className="a-tp on">
          <TopicLogo n={t.number} tone={tn} />
          <RenameInput t={t} onDone={stopRename} />
        </div>
      </div>
    );
  }
  const tab = { type: 'topic' as const, key: t.key };
  const ip = intentProps(to);
  if (mini) {
    return (
      <Link
        to={to}
        className={`row ${active ? 'on' : ''}`}
        data-glide-row=""
        title={name}
        aria-label={name}
        {...ip}
        onClick={(e: React.MouseEvent) => {
          markPendingPreview(tab);
          ip.onClick(e);
        }}
        onDoubleClick={() => {
          openWorkTabPermanent(tab);
        }}
      >
        <TopicLogo n={t.number} tone={tn} mini />
      </Link>
    );
  }
  const canDrag: boolean = !!zoneInfo?.draggable && !!drag && t.kind === 'topic';
  const dropMode = (): 'reorder' | 'reparent' | 'none' => {
    if (!canDrag || !drag || !zoneInfo) return 'none';
    const cur: SideDragItem | null = drag.getItem();
    const src: SnapshotTopic | null = drag.getTopic();
    if (!cur || cur.kind !== 'topic') return 'none';
    return topicDropMode({
      srcKey: cur.key,
      srcZone: cur.zone,
      srcProjectKey: cur.projectKey,
      srcHasProject: !!src?.project_key,
      srcIsChat: Boolean(src?.chat || src?.outside || (src && !topicAllows(src, 'topic_move'))),
      targetKey: t.key,
      targetZone: zoneInfo.zone,
      targetProjectKey: zoneInfo.projectKey,
      canPin: Boolean(pin && src && topicAllows(src, 'topic_pin')),
      canMoveTopic: drag.canMoveTopic() && drag.canMoveFromSource(src),
      canDropIntoProject: drag.canDropIntoProject,
      canReorderProject: drag.canReorderProject(),
    });
  };
  const row = (
    <Link
      to={to}
      data-glide-row=""
      className={`a-tp${active ? ' on' : ''}${unread ? ' unseen' : ''}${!bright && (v.cancelled || tn === 'idle') ? ' dim' : ''}${calm && !bright && !active ? ' is-calm' : ''}${retiredStopped ? ' is-retired-stopped' : ''}`}
      title={rowTitle}
      aria-label={unread ? `${name}（做完还没看）` : rowTitle}
      data-retired-stopped={retiredStopped ? '1' : undefined}
      draggable={canDrag ? false : undefined}
      {...hoverPrefetch(qc, t.key)}
      {...ip}
      onClick={(e: React.MouseEvent) => {
        if (stopped) markStoppedTopicSeen(t.key, stoppedFailureSig(t));
        markPendingPreview(tab);
        ip.onClick(e);
      }}
      onContextMenu={menuOn ? (e: React.MouseEvent) => onRowMenu(t, e, rid) : undefined}
      onDoubleClick={() => {
        openWorkTabPermanent(tab);
      }}
    >
      <TopicLogo n={t.number} tone={tn} />
      <span className="a-tt">{t.title}</span>
      {pinned ? <Pin className="a-pin-mark" aria-label="已置顶" data-testid="side-pin-mark" /> : null}
      {/* 群里同事开的话题，行尾写是谁（用户自己开的不写） */}
      {byMember(t) ? <span className="a-tby">{starterWords(t).replace(/发起$/u, '')}</span> : t.updated_at ? <RelTime at={t.updated_at} /> : null}
      {unread ? <i className="a-blue" aria-label="做完还没看" /> : null}
    </Link>
  );
  const hasRerun: boolean = Boolean(rerun);
  const hasPin: boolean = !!(pin && t.kind === 'topic' && topicAllows(t, 'topic_pin'));
  const hasMore: boolean = t.kind === 'topic';
  const actCount: number = (hasRerun ? 1 : 0) + (hasPin ? 1 : 0) + (hasMore ? 1 : 0);
  const actions: boolean = actCount > 0;
  if (!actions && !canDrag && !browserControl) {
    if (rowRef || dataIndex !== undefined) {
      return <div ref={rowRef} data-index={dataIndex} className="a-tpw">{row}</div>;
    }
    return row;
  }
  const actCls: string = actCount >= 3 ? ' has-three-acts' : actCount === 2 ? ' has-two-acts' : actions ? ' has-one-act' : '';
  const triggerRerun = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.preventDefault();
    e.stopPropagation();
    if (!rerun || rerunning) return;
    setRerunning(true);
    void sendOp(
      { op_id: newOpId(), kind: 'recover', topic_key: t.key, payload: { ...rerun.payload } },
      qc,
    ).then((res) => {
      if (res.phase === 'done') toast.success(`已发起「${rerun.label}」`);
      else if (res.phase === 'failed') toast.error(res.message || '快捷重跑失败，可点进话题再试');
    }).finally(() => {
      setRerunning(false);
    });
  };
  return (
    <div
      ref={rowRef}
      data-index={dataIndex}
      className={`a-tpw${active ? ' is-on' : ''}${pinned ? ' pinned' : ''}${actCls}${moreOpen ? ' menu-open' : ''}${browserControl ? ' has-browser' : ''}${dragCls}`}
      data-topic-key={t.key}
      draggable={canDrag}
      onDragStart={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        e.dataTransfer.effectAllowed = 'copyMove';
        e.dataTransfer.setData('text/plain', t.key);
        drag.begin({ kind: 'topic', key: t.key, zone: zoneInfo.zone, projectKey: zoneInfo.projectKey }, t);
      } : undefined}
      onDragOver={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        const mode = dropMode();
        if (mode === 'none') return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        if (mode === 'reparent') {
          if (zoneInfo.zone === 'project' && zoneInfo.projectKey) drag.hover({ kind: 'project-into', key: zoneInfo.projectKey });
          else if (zoneInfo.zone === 'loose') drag.hover({ kind: 'loosezone', key: 'loose' });
          return;
        }
        drag.hover({ kind: 'topic', key: t.key, zone: zoneInfo.zone, edge: calcEdge(e) });
      } : undefined}
      onDrop={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        const mode = dropMode();
        if (mode === 'none') return;
        e.preventDefault();
        e.stopPropagation();
        drag.dropOnTopic(t, zoneInfo, calcEdge(e));
      } : undefined}
      onDragEnd={canDrag && drag ? () => drag.end() : undefined}
    >
      {row}
      {browserControl ? (
        <TopicBrowserGlobe topicKey={t.key} topicNumber={t.number} name={name} control={browserControl} />
      ) : null}
      {actions ? (
        <div className="a-tacts">
          {hasRerun && rerun ? (
            <button
              type="button"
              className="a-rerunb"
              disabled={rerunning}
              aria-label={`${name} ${rerun.label}`}
              title={`快捷重跑：${rerun.label}`}
              data-testid="side-topic-rerun-btn"
              onClick={triggerRerun}
            >
              <RotateCw aria-hidden="true" className={rerunning ? 'spin' : undefined} />
            </button>
          ) : null}
          {hasPin ? <PinButton t={t} className="a-pinb" /> : null}
          {hasMore ? (
            <button
              type="button"
              className="a-moreb"
              aria-label={`${name} 更多操作`}
              title="更多操作"
              aria-haspopup="menu"
              aria-expanded={moreOpen}
              data-testid="side-topic-more-btn"
              onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                onRowMenu(t, e, rid, { anchor: e.currentTarget, triggerId: rid });
              }}
            >
              <MoreHorizontal aria-hidden="true" />
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

/** 侧栏「等你」区里管家或专项负责人的紧凑单行入口：与 TopicRow 同高对齐，点开直达管家或负责人对话 */
const WaitingRoleRow = React.memo(function WaitingRoleRow({ t, project, active: here }: {
  t: SnapshotTopic; project?: SnapshotProject; active: boolean;
}) {
  const qc = useQueryClient();
  const isButler: boolean = t.kind === 'butler';
  const to: string = isButler
    ? '/butler'
    : project
      ? `/projects/${encodeURIComponent(project.key)}`
      : `/topics/${encodeURIComponent(t.key)}`;
  const tab = isButler
    ? ({ type: 'butler' as const, key: 'butler' })
    : project
      ? ({ type: 'project' as const, key: project.key })
      : ({ type: 'topic' as const, key: t.key });
  const label: string = isButler ? '管家' : project ? `${project.title} · 负责人` : t.title;
  const active: boolean = useNavOn((p: string) => p === to, here ? to : '');
  const ip = intentProps(to);
  const hover = project ? hoverProject(qc, project.key) : {};
  return (
    <Link
      to={to}
      data-glide-row=""
      className={`a-tp${active ? ' on' : ''}`}
      title={`${label}（等你回复）`}
      {...hover}
      {...ip}
      onClick={(e: React.MouseEvent) => {
        markPendingPreview(tab);
        ip.onClick(e);
      }}
      onDoubleClick={() => {
        openWorkTabPermanent(tab);
      }}
    >
      <span className="a-tlogo a-tlogo-role">
        <span className="a-st-rail" aria-hidden="true">
          <Dot tone="waiting" />
        </span>
        <RoleAvatar name={isButler ? 'butler' : project?.avatar} size={18} />
      </span>
      <span className="a-tt">{label}</span>
      {t.updated_at ? <RelTime at={t.updated_at} /> : null}
    </Link>
  );
});

/** 侧栏最上面的「等你」区（置顶上方）：只收在等用户回复/确认/网页签接手的话题、管家和负责人；
 *  没有等你项时整块不画；超过 WAITING_SHOWN + 1 条时折成“其余 N 个等你”，展开态记在这台浏览器上。 */
const WaitingGroup = React.memo(function WaitingGroup({
  items, projectByKey, activeTopicKey, activeProjectKey, onButler, canPin,
}: {
  items: readonly SnapshotTopic[];
  projectByKey: ReadonlyMap<string, SnapshotProject>;
  activeTopicKey: string;
  activeProjectKey: string;
  onButler: boolean;
  canPin: boolean;
}) {
  const [open, setOpen] = useState<boolean>(() => pref('grp.waiting', '0') === '1');
  const n: number = waitingShown(items.length, open);
  const toggle = (): void => {
    setPref('grp.waiting', open ? '0' : '1');
    setOpen(!open);
  };
  const previewLabel = (t: SnapshotTopic): string => {
    if (t.kind === 'butler') return '管家';
    if (isLeadTopic(t)) return projectByKey.get(t.project_key ?? '')?.title ?? t.title;
    return t.number ? `T${t.number}` : t.title;
  };
  return (
    <div className="a-waiting" aria-label="等你" data-testid="side-waiting-group">
      <div className="sec ss-h a-wait-h">
        <span className="a-wait-hl">
          <Dot tone="waiting" />
          <span>等你</span>
        </span>
        <b>{items.length}</b>
      </div>
      {items.slice(0, n).map((t: SnapshotTopic) => {
        if (t.kind === 'topic') {
          return <TopicRow key={t.key} t={t} active={t.key === activeTopicKey} waiting pin={canPin} bright />;
        }
        const project: SnapshotProject | undefined = t.project_key ? projectByKey.get(t.project_key) : undefined;
        const active: boolean = t.kind === 'butler'
          ? onButler
          : project
            ? activeProjectKey === project.key
            : t.key === activeTopicKey;
        return <WaitingRoleRow key={t.key} t={t} project={project} active={active} />;
      })}
      {items.length > n ? (
        <button type="button" className="ss-more" aria-expanded={false} data-testid="side-waiting-toggle" onClick={toggle}>
          <span>其余 {items.length - n} 个等你</span>
          <span className="ss-ids">{items.slice(n).map(previewLabel).join('、')}</span>
          <ChevronRight aria-hidden="true" />
        </button>
      ) : open && waitingShown(items.length, false) < items.length ? (
        <button type="button" className="ss-more" aria-expanded data-testid="side-waiting-toggle" onClick={toggle}>收起</button>
      ) : null}
    </div>
  );
});

/** 侧栏最上面的「置顶」：按置顶先后，超过 PIN_SHOWN 个时其余折成“其余 N 个置顶”，
 *  展开与否记在这台浏览器上（同“在做”的展开）。没有置顶的话题时整块不画 */
const PinnedGroup = React.memo(function PinnedGroup({ pins, activeTopicKey, stoppedKeys, dragEnabled }: {
  pins: SnapshotTopic[]; activeTopicKey: string; stoppedKeys: ReadonlySet<string>; dragEnabled: boolean;
}) {
  const [open, setOpen] = useState<boolean>(() => pref('grp.pinned', '0') === '1');
  const drag: SideDragActions | null = useContext(SideDragCtx);
  const zoneDrag = useZoneDropState();
  const n: number = pinsShown(pins.length, open);
  const toggle = (): void => {
    setPref('grp.pinned', open ? '0' : '1');
    setOpen(!open);
  };
  const zoneValue = useMemo<TopicZoneInfo>(() => ({
    zone: 'pinned',
    draggable: dragEnabled,
  }), [dragEnabled]);
  const pinZoneOver: boolean = zoneDrag.overKind === 'pinzone';
  const curItem: SideDragItem | null = drag?.getItem() ?? null;
  const canDropPin: boolean = dragEnabled && zoneDrag.kind === 'topic' && curItem?.kind === 'topic' && curItem.zone !== 'pinned';
  const isOn = (t: SnapshotTopic): boolean => t.key === activeTopicKey;
  return (
    <div
      className={`a-pins${pinZoneOver ? ' drag-over' : ''}`}
      aria-label="置顶"
      data-testid="side-pinned-group"
      onDragOver={canDropPin && drag ? (e: React.DragEvent) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        drag.hover({ kind: 'pinzone', key: 'pinned' });
      } : undefined}
      onDrop={canDropPin && drag ? (e: React.DragEvent) => {
        e.preventDefault();
        e.stopPropagation();
        drag.dropOnPinZone();
      } : undefined}
    >
      <div className="sec ss-h">
        <span>置顶</span>
        <b>{pins.length}</b>
      </div>
      <TopicZoneCtx.Provider value={zoneValue}>
        {pins.slice(0, n).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin bright />)}
      </TopicZoneCtx.Provider>
      {pins.length > n ? (
        <button type="button" className="ss-more" aria-expanded={false} onClick={toggle}>
          <span>其余 {pins.length - n} 个置顶</span>
          <span className="ss-ids">{pins.slice(n).map((t: SnapshotTopic) => (t.number ? `T${t.number}` : t.title)).join('、')}</span>
          <ChevronRight aria-hidden="true" />
        </button>
      ) : open && pinsShown(pins.length, false) < pins.length ? (
        <button type="button" className="ss-more" aria-expanded onClick={toggle}>收起</button>
      ) : null}
    </div>
  );
});

/** 收起的窄条侧栏：先是等你、在做这些（最多 12 个），一条细线，再是其余置顶的话题（已在上面的不重画） */
const MiniTopics: React.FC<{ hotOnes: SnapshotTopic[]; pins: SnapshotTopic[]; isOn: (t: SnapshotTopic) => boolean; stoppedKeys: ReadonlySet<string> }> = ({ hotOnes, pins, isOn, stoppedKeys }) => {
  const hotKeys = new Set<string>(hotOnes.map((t: SnapshotTopic) => t.key));
  const rest: SnapshotTopic[] = pins.filter((t: SnapshotTopic) => !hotKeys.has(t.key));
  return (
    <>
      {hotOnes.map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} mini />)}
      {rest.length && hotOnes.length ? <i className="a-minisep" aria-hidden="true" /> : null}
      {rest.map((t: SnapshotTopic) => <TopicRow key={`pin-${t.key}`} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} mini />)}
    </>
  );
};

/** 管家、全部专项与群聊共用的分组话题列表与单行轻折叠组尾：
 *  默认露 max(3, 动态数) 条（活的全露、不足 3 条时用近期静默话题补齐并微退让）、绝不折 1 条、原地按 +25 无上限展开；
 *  只看活跃时附「已隐藏 N 个静默话题 · 显示」（点击统一按默认再多一步展开，剩 ≤ 26 条一步展全）。 */
const GroupTopicList = React.memo(function GroupTopicList({
  ordered, hotKeys, stoppedKeys, retiredStoppedKeys, activeTopicKey, retainedKeys, canPin, filtering, activeOnly, ascending = false,
  extraShown, onExpand, onOpenHistory, revealCalm, onRevealCalm, onHideCalm, allowVirtual = true,
}: {
  ordered: readonly SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys?: ReadonlySet<string>;
  activeTopicKey: string;
  retainedKeys?: ReadonlySet<string>;
  canPin: boolean;
  filtering: boolean;
  activeOnly: boolean;
  ascending?: boolean;
  extraShown: number;
  onExpand: (next: number) => void;
  onOpenHistory?: () => void;
  revealCalm: boolean;
  onRevealCalm: () => void;
  onHideCalm: () => void;
  allowVirtual?: boolean;
}) {
  const scroller: React.RefObject<HTMLDivElement | null> | null = useContext(SideScrollerCtx);
  // 锁定本次展开前已经露出的保底键：展开后在窗口内点选任意话题不再改写展开窗口长度或把分割线挤走
  const prevExtraRef = useRef<number>(extraShown);
  const expandAnchorRef = useRef<ReadonlySet<string>>(EMPTY_STRING_SET);
  if (extraShown > 0 && prevExtraRef.current === 0) {
    const keys = new Set<string>();
    if (activeTopicKey) keys.add(activeTopicKey);
    if (retainedKeys) {
      for (const k of retainedKeys) keys.add(k);
    }
    expandAnchorRef.current = keys.size > 0 ? keys : EMPTY_STRING_SET;
  } else if (extraShown === 0 && expandAnchorRef.current.size > 0) {
    expandAnchorRef.current = EMPTY_STRING_SET;
  }
  prevExtraRef.current = extraShown;
  const sel = filtering
    ? null
    : selectGroupTopics({
        ordered,
        hotKeys,
        activeKey: activeTopicKey,
        retainKeys: retainedKeys,
        expandAnchorKeys: extraShown > 0 ? expandAnchorRef.current : undefined,
        extraShown,
        activeOnly: activeOnly && !revealCalm,
      });
  const useVirtual: boolean = Boolean(
    allowVirtual
    && scroller
    && (filtering ? ordered.length : (sel?.shown.length ?? 0)) >= SIDE_TOPIC_VIRTUAL_MIN,
  );
  usePreserveScrollOnSwitch(scroller, useVirtual);
  if (filtering) {
    if (useVirtual && scroller) {
      return (
        <VirtualRows
          items={ordered}
          scroller={scroller}
          min={SIDE_TOPIC_VIRTUAL_MIN}
          overscan={8}
          gap={1}
          estimate={() => 32}
          keyOf={(t: SnapshotTopic) => t.key}
          row={(t: SnapshotTopic, _i: number, p: RowProps | null) => (
            <TopicRow
              rowRef={p?.ref}
              dataIndex={p?.['data-index']}
              t={t}
              active={t.key === activeTopicKey}
              stopped={stoppedKeys.has(t.key)}
              retiredStopped={Boolean(retiredStoppedKeys?.has(t.key))}
              pin={canPin}
              calm={!hotKeys.has(t.key)}
            />
          )}
        />
      );
    }
    return (
      <>
        {ordered.map((t: SnapshotTopic) => (
          <TopicRow
            key={t.key}
            t={t}
            active={t.key === activeTopicKey}
            stopped={stoppedKeys.has(t.key)}
            retiredStopped={Boolean(retiredStoppedKeys?.has(t.key))}
            pin={canPin}
            calm={!hotKeys.has(t.key)}
          />
        ))}
      </>
    );
  }
  if (!sel) return null;
  const morePrefix: string = ascending ? '其余' : '更早的';
  const divPrefix: string = ascending ? '已原地展开' : '更早 · 已原地展开';
  const hasCalmInGroup: boolean = ordered.some((t: SnapshotTopic) => !hotKeys.has(t.key));
  const renderDivider = (): React.ReactNode => (
    <div className="a-exp-div" data-testid="side-group-divider">
      <span>{divPrefix} {sel.expandedCount} 条</span>
      <button
        type="button"
        className="a-exp-act"
        data-testid="side-group-collapse"
        onClick={() => {
          onExpand(0);
          if (activeOnly && revealCalm) onHideCalm();
        }}
      >
        {activeOnly && revealCalm ? '重新隐藏' : '收起'}
      </button>
    </div>
  );
  return (
    <>
      {useVirtual && scroller ? (
        <VirtualRows
          items={sel.shown}
          scroller={scroller}
          min={SIDE_TOPIC_VIRTUAL_MIN}
          overscan={8}
          gap={1}
          estimate={(t: SnapshotTopic) => (sel.expandedDividerKey && t.key === sel.expandedDividerKey ? 74 : 32)}
          keyOf={(t: SnapshotTopic) => t.key}
          row={(t: SnapshotTopic, _i: number, p: RowProps | null) => {
            if (sel.expandedDividerKey && t.key === sel.expandedDividerKey) {
              return (
                <div ref={p?.ref} data-index={p?.['data-index']} style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                  {renderDivider()}
                  <TopicRow
                    t={t}
                    active={t.key === activeTopicKey}
                    stopped={stoppedKeys.has(t.key)}
                    retiredStopped={Boolean(retiredStoppedKeys?.has(t.key))}
                    pin={canPin}
                    calm={!hotKeys.has(t.key)}
                  />
                </div>
              );
            }
            return (
              <TopicRow
                rowRef={p?.ref}
                dataIndex={p?.['data-index']}
                t={t}
                active={t.key === activeTopicKey}
                stopped={stoppedKeys.has(t.key)}
                retiredStopped={Boolean(retiredStoppedKeys?.has(t.key))}
                pin={canPin}
                calm={!hotKeys.has(t.key)}
              />
            );
          }}
        />
      ) : (
        sel.shown.map((t: SnapshotTopic) => (
          <React.Fragment key={t.key}>
            {sel.expandedDividerKey && t.key === sel.expandedDividerKey ? renderDivider() : null}
            <TopicRow
              t={t}
              active={t.key === activeTopicKey}
              stopped={stoppedKeys.has(t.key)}
              retiredStopped={Boolean(retiredStoppedKeys?.has(t.key))}
              pin={canPin}
              calm={!hotKeys.has(t.key)}
            />
          </React.Fragment>
        ))
      )}
      {activeOnly && !revealCalm && sel.hiddenCalmCount > 0 ? (
        <div className="a-gfoot a-gfoot-calm" data-testid="side-group-hidden-calm">
          <span className="a-gfoot-note" title={`已隐藏 ${sel.hiddenCalmCount} 个静默话题`}>
            <EyeOff aria-hidden="true" />
            <span>已隐藏 {sel.hiddenCalmCount} 个静默话题</span>
          </span>
          <button
            type="button"
            className="a-gfoot-btn"
            data-testid="side-group-reveal-calm"
            onClick={() => {
              const next: number = nextExtraOnRevealCalm({
                ordered,
                hotKeys,
                activeKey: activeTopicKey,
                retainKeys: retainedKeys,
                extraShown,
              });
              if (next !== extraShown) onExpand(next);
              onRevealCalm();
            }}
          >
            显示
          </button>
        </div>
      ) : sel.hiddenCount > 0 && !sel.isExpanded ? (
        <div className="a-gfoot a-gfoot-more-row">
          <button
            type="button"
            className="a-more a-gmore"
            data-testid="side-group-more"
            title={`原地展开 ${sel.nextStepCount} 个话题`}
            onClick={() => onExpand(sel.nextExtra)}
          >
            <span className="a-st-rail" aria-hidden="true" />
            <span className="a-gmore-label">{morePrefix} {sel.hiddenCount} 个</span>
          </button>
          {onOpenHistory ? (
            <button
              type="button"
              className="a-gfoot-btn a-gmore-search"
              data-testid="side-group-search"
              title={`在本组全部 ${ordered.length} 个话题中搜索或快速切换`}
              onClick={onOpenHistory}
            >
              <Search aria-hidden="true" />
              <span>搜本组</span>
            </button>
          ) : null}
          {activeOnly && revealCalm && hasCalmInGroup ? (
            <button
              type="button"
              className="a-gfoot-btn"
              data-testid="side-group-hide-calm"
              onClick={() => {
                onExpand(0);
                onHideCalm();
              }}
            >
              隐藏静默
            </button>
          ) : null}
        </div>
      ) : sel.isExpanded ? (
        <div className="a-gfoot a-gfoot-expanded" data-testid="side-group-foot">
          <div className="a-gfoot-acts">
            {sel.hiddenCount > 0 ? (
              <button
                type="button"
                className="a-gfoot-more"
                data-testid="side-group-more"
                title={`还有 ${sel.hiddenCount} 个话题可原地展开`}
                onClick={() => onExpand(sel.nextExtra)}
              >
                {sel.hiddenCount <= GROUP_EXPAND_STEP + 1
                  ? `展开其余 ${sel.hiddenCount} 个`
                  : `再展开 ${sel.nextStepCount} 个`}
              </button>
            ) : (
              <span className="a-gfoot-done">已全部展开</span>
            )}
            <div className="a-gfoot-right">
              {onOpenHistory ? (
                <button
                  type="button"
                  className="a-gfoot-btn a-gmore-search"
                  data-testid="side-group-search"
                  title={`在本组全部 ${ordered.length} 个话题中搜索或快速切换`}
                  onClick={onOpenHistory}
                >
                  <Search aria-hidden="true" />
                  <span>搜本组</span>
                </button>
              ) : null}
              <button
                type="button"
                className="a-gfoot-btn"
                data-testid="side-group-collapse"
                onClick={() => {
                  onExpand(0);
                  if (activeOnly && revealCalm) onHideCalm();
                }}
              >
                {activeOnly && revealCalm ? '重新隐藏' : '收起'}
              </button>
            </div>
          </div>
        </div>
      ) : activeOnly && revealCalm && hasCalmInGroup ? (
        <div className="a-gfoot a-gfoot-calm" data-testid="side-group-hide-calm-row">
          <span className="a-gfoot-note" title="已显示本组静默话题">
            <span>已显示本组静默话题</span>
          </span>
          <button
            type="button"
            className="a-gfoot-btn"
            data-testid="side-group-hide-calm"
            onClick={() => {
              onExpand(0);
              onHideCalm();
            }}
          >
            重新隐藏
          </button>
        </div>
      ) : null}
    </>
  );
});

const ProjectGroup = React.memo(function ProjectGroup({
  x, leadUnread, stoppedKeys, retiredStoppedKeys, qKeys, topicSort, onProject = false, activeTopicKey = '', retainedKeys,
  filtering = false, filteredTopics, topicOrder, draggableProject = false, dragEnabled = false,
  canNew = false, activeOnly = false, scoped = false, onToggleScope: onToggleProjectScope, foldSignal, onOpenChange,
  allowVirtualTopics = true, rowRef, dataIndex,
}: {
  x: SideProject;
  leadUnread: number;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys?: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  topicSort: SideTopicSort;
  onProject?: boolean;
  activeTopicKey?: string;
  retainedKeys?: ReadonlySet<string>;
  filtering?: boolean;
  filteredTopics?: SnapshotTopic[];
  topicOrder?: readonly string[];
  draggableProject?: boolean;
  dragEnabled?: boolean;
  canNew?: boolean;
  activeOnly?: boolean;
  scoped?: boolean;
  onToggleScope?: (target: QuickScope) => void;
  foldSignal?: FoldSignal;
  onOpenChange?: (open: boolean) => void;
  allowVirtualTopics?: boolean;
  rowRef?: RowProps['ref'];
  dataIndex?: number;
}) {
  const qc = useQueryClient();
  const drag: SideDragActions | null = useContext(SideDragCtx);
  const headerRef = useRef<HTMLDivElement>(null);
  const { p } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const caps: ActionCaps = useContext(SideCapsCtx);
  const canPin: boolean = caps.canPin;
  const pFlags = projectActionFlags(p, caps);
  const canProjectRename: boolean = pFlags.rename;
  const canProjectAvatar: boolean = pFlags.avatar;
  const rid: string = `proj:${p.key}`;
  const editingProj: boolean = useRenaming(rid);
  const moreOpen: boolean = useSideMenuOpen(rid);
  const projDragCls: string = useProjectDragCls(p.key);
  const isDropInto: boolean = projDragCls.includes('drag-into');
  useEffect(() => (editingProj ? () => stopRenameIf(rid) : undefined), [editingProj, rid]);
  const sourceTopics: SnapshotTopic[] = filteredTopics ?? x.topics;
  // 有等你、停住、可能卡住、在做或专项自己被护栏停住时默认展开；手动收起过的照手动的
  const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.stuck > 0 || x.running > 0 || isHalted(p);
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref(`grp.${p.key}`, '');
    return saved ? saved === '1' : attention;
  });
  const [extraShown, setExtraShown] = useState<number>(() => {
    const saved: ProjectExpandMemo | undefined = projectExpandMemo.get(p.key);
    if (!saved || saved.topicSort !== topicSort) return 0;
    if (foldSignal && foldSignal.seq !== saved.foldSeq && !foldSignal.open) return 0;
    return saved.extraShown;
  });
  const [revealCalm, setRevealCalm] = useState<boolean>(() => {
    const saved: ProjectExpandMemo | undefined = projectExpandMemo.get(p.key);
    if (!saved || saved.activeOnly !== activeOnly) return false;
    return saved.revealCalm;
  });
  useEffect(() => {
    if (extraShown === 0 && !revealCalm) {
      projectExpandMemo.delete(p.key);
      return;
    }
    if (projectExpandMemo.size > 500) projectExpandMemo.clear();
    projectExpandMemo.set(p.key, {
      extraShown,
      revealCalm,
      foldSeq: foldSignal?.seq ?? 0,
      topicSort,
      activeOnly,
    });
  }, [p.key, extraShown, revealCalm, foldSignal?.seq, topicSort, activeOnly]);
  const [lastFoldSeq, setLastFoldSeq] = useState<number>(foldSignal?.seq ?? 0);
  if (foldSignal && foldSignal.seq !== lastFoldSeq) {
    setLastFoldSeq(foldSignal.seq);
    const nextOpen: boolean = foldSignal.open;
    if (open !== nextOpen) setOpen(nextOpen);
    if (!nextOpen && extraShown !== 0) setExtraShown(0);
  }
  const [wasSort, setWasSort] = useState<SideTopicSort>(topicSort);
  if (wasSort !== topicSort) {
    setWasSort(topicSort);
    if (extraShown !== 0) setExtraShown(0);
  }
  const [wasActiveOnly, setWasActiveOnly] = useState<boolean>(activeOnly);
  if (wasActiveOnly !== activeOnly) {
    setWasActiveOnly(activeOnly);
    if (revealCalm) setRevealCalm(false);
  }
  const here: string = onProject ? base : activeTopicKey;
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = filtering || scoped ? true : open;
  const alertStopped = useMemo<ReadonlySet<string>>(
    () => (show ? activeStoppedKeys(stoppedKeys, retiredStoppedKeys) : EMPTY_STRING_SET),
    [show, stoppedKeys, retiredStoppedKeys],
  );
  const hotKeys = useMemo<ReadonlySet<string>>(() => {
    if (!show) return EMPTY_STRING_SET;
    const keys = new Set<string>();
    for (const t of sourceTopics) {
      if (isLiveTopic(t, alertStopped, qKeys, true, retiredStoppedKeys)) keys.add(t.key);
    }
    return keys;
  }, [show, sourceTopics, alertStopped, qKeys, retiredStoppedKeys]);
  const ordered = useMemo<readonly SnapshotTopic[]>(() => {
    if (!show) return EMPTY_TOPICS;
    const sortCtx = { stoppedKeys: alertStopped, retiredStoppedKeys, qKeys };
    if (topicSort !== 'status') return sortSideTopics(sourceTopics, topicSort, sortCtx);
    const hotTopics: SnapshotTopic[] = sortSideTopics(sourceTopics.filter((t: SnapshotTopic) => hotKeys.has(t.key)), 'status', sortCtx);
    const calmTopics: SnapshotTopic[] = sortSideTopics(sourceTopics.filter((t: SnapshotTopic) => !hotKeys.has(t.key)), 'status', sortCtx);
    return filtering
      ? [...hotTopics, ...calmTopics]
      : [...hotTopics, ...applySavedOrder(calmTopics, (t: SnapshotTopic) => t.key, topicOrder, { newFirst: true })];
  }, [show, sourceTopics, hotKeys, alertStopped, retiredStoppedKeys, qKeys, topicSort, filtering, topicOrder]);
  const lead: SnapshotTopic | undefined = x.lead;
  const halted: boolean = isHalted(p);
  const actCount: number = x.waiting + x.stopped + x.stuck + (halted ? 1 : 0);
  const actTitle: string = [
    x.waiting ? `${x.waiting} 等你` : '',
    x.stopped + (halted ? 1 : 0) ? `${x.stopped + (halted ? 1 : 0)} 停住了${halted ? `（专项${haltWords(p)}）` : ''}` : '',
    x.stuck ? `${x.stuck} 可能卡住` : '',
  ].filter(Boolean).join(' · ');
  const cnt: React.ReactNode = actCount > 0
    ? <em className={`a-cnt wait${halted ? ' halt' : ''}`} title={actTitle}>{actCount}</em>
    : x.running
      ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em>
      : leadUnread > 0
        ? <em className="a-cnt unread" title={`负责人对话 ${leadUnread} 条未读`}>{leadUnread > 99 ? '99+' : leadUnread}</em>
        : null;
  const toggle = (): void => {
    const next: boolean = !show;
    setPref(`grp.${p.key}`, next ? '1' : '0');
    setOpen(next);
    onOpenChange?.(next);
  };
  const leadRole = selectRoleActivity(lead, { qKeys });
  const leadBusy: boolean = x.leadLive || leadRole.live;
  const leadTone: ToneKey = x.leadWaiting || leadRole.waiting ? 'waiting' : leadRole.tone;
  // 专项里有话题做完没看（负责人代表整个专项的有结果）：负责人不忙时头像角上亮「有结果」的点，点进专项页就记为看过
  const leadResult: boolean = !leadBusy && Boolean(lead && selectTopicView(lead, { qKeys }).unreadResult);
  const zoneDraggable: boolean = dragEnabled && !filtering;
  const zoneValue = useMemo<TopicZoneInfo>(() => ({
    zone: 'project',
    projectKey: p.key,
    draggable: zoneDraggable,
  }), [p.key, zoneDraggable]);
  const canDragProj: boolean = dragEnabled && draggableProject && !filtering && !!drag && !editingProj;
  const canAcceptDrop: boolean = dragEnabled && !filtering && !!drag && !editingProj;
  const canNewHere: boolean = canNew && pFlags.newTopic;
  const onToggleScope = useMemo(
    () => (onToggleProjectScope ? () => onToggleProjectScope(p.key) : undefined),
    [onToggleProjectScope, p.key],
  );
  const projectMenuOn: boolean = canProjectRename || canProjectAvatar || canNewHere || Boolean(onToggleScope);
  const newTo: string = `/new?project=${encodeURIComponent(p.key)}`;
  const onProjectDragOver = canAcceptDrop && drag ? (e: React.DragEvent): void => {
    const cur: SideDragItem | null = drag.getItem();
    if (!cur || cur.kind !== 'project') return;
    if (!draggableProject || cur.key === p.key) {
      drag.hover(null);
      return;
    }
    const headerEl: HTMLDivElement | null = headerRef.current;
    if (!headerEl) return;
    const edge: DropEdge | null = drag.resolveProjectEdge(p.key, e.clientY, headerEl.getBoundingClientRect());
    if (!edge) {
      drag.hover(null);
      return;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    drag.hover({ kind: 'project', key: p.key, edge });
  } : undefined;
  return (
    <div
      ref={rowRef}
      data-index={dataIndex}
      className={`a-grp${show ? ' open' : ''}${projDragCls}`}
      data-project-key={p.key}
      onDragEnter={onProjectDragOver}
      onDragOver={onProjectDragOver}
      onDrop={canAcceptDrop && drag ? (e: React.DragEvent) => {
        const cur: SideDragItem | null = drag.getItem();
        if (!cur || cur.kind !== 'project') return;
        if (!draggableProject || cur.key === p.key) return;
        const headerEl: HTMLDivElement | null = headerRef.current;
        if (!headerEl) return;
        const edge: DropEdge | null = drag.resolveProjectEdge(p.key, e.clientY, headerEl.getBoundingClientRect());
        if (!edge) return;
        e.preventDefault();
        e.stopPropagation();
        drag.dropOnProject(p.key, edge);
      } : undefined}
    >
      <div
        ref={headerRef}
        className={`a-grph${onProject ? ' on' : ''}${editingProj ? ' a-proj-editing' : ''}${moreOpen ? ' menu-open' : ''}`}
        data-glide-row=""
        draggable={canDragProj}
        onDragStart={canDragProj && drag ? (e: React.DragEvent) => {
          e.dataTransfer.effectAllowed = 'copyMove';
          e.dataTransfer.setData('text/plain', p.key);
          drag.begin({ kind: 'project', key: p.key });
        } : undefined}
        onDragOver={canAcceptDrop && drag ? (e: React.DragEvent) => {
          const cur: SideDragItem | null = drag.getItem();
          if (!cur || cur.kind !== 'topic') return;
          if (drag.canDropIntoProject(p.key)) {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            drag.hover({ kind: 'project-into', key: p.key });
          }
        } : undefined}
        onDrop={canAcceptDrop && drag ? (e: React.DragEvent) => {
          const cur: SideDragItem | null = drag.getItem();
          if (!cur || cur.kind !== 'topic') return;
          if (drag.canDropIntoProject(p.key)) {
            e.preventDefault();
            e.stopPropagation();
            if (drag.dropTopicIntoProject(p)) {
              setPref(`grp.${p.key}`, '1');
              setOpen(true);
            }
          }
        } : undefined}
        onDragEnd={canDragProj && drag ? () => drag.end() : undefined}
        onContextMenu={projectMenuOn && !editingProj ? (e: React.MouseEvent) => onProjectMenu(p, e, rid, { scoped, onToggleScope }) : undefined}
      >
        <button type="button" className="a-chev" aria-label={show ? `收起 ${p.title}` : `展开 ${p.title}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        {editingProj ? (
          <div className="a-gname a-gname-editing">
            <span className="a-project-avatar">
              <RoleAvatar name={p.avatar} />
            </span>
            <ProjectRenameInput p={p} onDone={stopRename} />
          </div>
        ) : (
          <Link
            to={base}
            className={`a-gname${onProject ? ' on' : ''}`}
            title={`${p.title}（点开直达负责人对话）${p.goal ? `\n${p.goal}` : ''}`}
            draggable={canDragProj ? false : undefined}
            {...hoverProject(qc, p.key)}
            onClick={() => {
              markPendingPreview({ type: 'project', key: p.key });
            }}
            onDoubleClick={() => {
              openWorkTabPermanent({ type: 'project', key: p.key });
            }}
          >
            <span className="a-project-avatar" title={leadBusy ? `负责人 · ${toneWord(leadTone)}` : leadResult ? `负责人 · ${toneWord('result')}` : '负责人'}>
              <RoleAvatar name={p.avatar} />
              {leadBusy ? <i className={`tone-${leadTone}`} /> : leadResult ? <i className="tone-result" /> : null}
            </span>
            <span className="a-gtitle">{p.title}</span>
          </Link>
        )}
        {!editingProj && isDropInto ? <span className="a-drop-pill" data-testid="side-drop-into-pill">归入</span> : null}
        {!editingProj && !isDropInto ? cnt : null}
        {!editingProj && !isDropInto ? (
          <span className="a-gacts">
            {canNewHere ? (
              <Link
                to={newTo}
                className="a-addb"
                aria-label={`在专项 ${p.title} 下开新话题`}
                title={`在「${p.title}」下开新话题`}
                data-testid="side-project-new-btn"
                draggable={false}
                {...intentProps(newTo)}
              >
                <Plus aria-hidden="true" />
              </Link>
            ) : null}
            <button
              type="button"
              className="a-moreb"
              aria-label={`专项 ${p.title} 更多操作`}
              title="更多操作"
              aria-haspopup="menu"
              aria-expanded={moreOpen}
              data-testid="side-project-more-btn"
              onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                onProjectMenu(p, e, rid, { scoped, onToggleScope, anchor: e.currentTarget, triggerId: rid });
              }}
            >
              <MoreHorizontal aria-hidden="true" />
            </button>
          </span>
        ) : null}
      </div>
      {show ? (
        <div className="a-grpb">
          <TopicZoneCtx.Provider value={zoneValue}>
            <GroupTopicList
              ordered={ordered}
              hotKeys={hotKeys}
              stoppedKeys={stoppedKeys}
              retiredStoppedKeys={retiredStoppedKeys}
              activeTopicKey={activeTopicKey}
              retainedKeys={retainedKeys}
              canPin={canPin}
              filtering={filtering}
              activeOnly={activeOnly}
              ascending={topicSort === 'number_asc'}
              extraShown={extraShown}
              onExpand={setExtraShown}
              onOpenHistory={() => openQuickSwitch(p.key)}
              revealCalm={revealCalm}
              onRevealCalm={() => setRevealCalm(true)}
              onHideCalm={() => setRevealCalm(false)}
              allowVirtual={allowVirtualTopics}
            />
          </TopicZoneCtx.Provider>
        </div>
      ) : null}
    </div>
  );
});

/** 置顶在对话树最顶端的「管家」节点（方案 B）：与活跃专项共用同一套树形折叠头，下挂直管独立话题 */
const ButlerGroup = React.memo(function ButlerGroup({
  butlerTopic, butlerUnread, numbered, hotKeys, stoppedKeys, retiredStoppedKeys, qKeys, snapLive, waiting, stopped, stuck, running,
  onButler = false, activeTopicKey = '', retainedKeys, launchOn, canPin, looseZone, showLooseDrop, looseDropOver, onHoverLoose, onDropLoose,
  extraShown, onExpand, topicSort, filtering = false, filteredTopics, activeOnly = false, scoped = false, onToggleScope, foldSignal, onOpenChange,
}: {
  butlerTopic: SnapshotTopic | undefined;
  butlerUnread: number;
  numbered: SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys?: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  snapLive: boolean;
  waiting: number;
  stopped: number;
  stuck: number;
  running: number;
  onButler?: boolean;
  activeTopicKey?: string;
  retainedKeys?: ReadonlySet<string>;
  launchOn: boolean;
  canPin: boolean;
  looseZone: TopicZoneInfo;
  showLooseDrop: boolean;
  looseDropOver: boolean;
  onHoverLoose: () => void;
  onDropLoose: () => void;
  extraShown: number;
  onExpand: (next: number) => void;
  topicSort: SideTopicSort;
  filtering?: boolean;
  filteredTopics?: SnapshotTopic[];
  activeOnly?: boolean;
  scoped?: boolean;
  onToggleScope?: (target: QuickScope) => void;
  foldSignal?: FoldSignal;
  onOpenChange?: (open: boolean) => void;
}) {
  const on: boolean = useNavOn(onHall, onButler ? '/butler' : '');
  const rid: string = React.useId();
  const moreOpen: boolean = useSideMenuOpen(rid);
  const sourceTopics: SnapshotTopic[] = filteredTopics ?? numbered;
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref('grp.__butler__', '');
    return saved ? saved === '1' : true;
  });
  const [revealCalm, setRevealCalm] = useState<boolean>(false);
  const [lastFoldSeq, setLastFoldSeq] = useState<number>(foldSignal?.seq ?? 0);
  if (foldSignal && foldSignal.seq !== lastFoldSeq) {
    setLastFoldSeq(foldSignal.seq);
    const nextOpen: boolean = foldSignal.open;
    if (open !== nextOpen) setOpen(nextOpen);
  }
  const [wasActiveOnly, setWasActiveOnly] = useState<boolean>(activeOnly);
  if (wasActiveOnly !== activeOnly) {
    setWasActiveOnly(activeOnly);
    if (revealCalm) setRevealCalm(false);
  }
  const here: string = onButler ? '/butler' : activeTopicKey;
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = filtering || scoped ? true : open;
  const toggle = (): void => {
    const next: boolean = !show;
    setPref('grp.__butler__', next ? '1' : '0');
    setOpen(next);
    onOpenChange?.(next);
  };
  const butlerRole = selectRoleActivity(butlerTopic, { qKeys, live: snapLive });
  const butlerBusy: boolean = butlerRole.live;
  const waitSum: number = waiting + stopped + stuck + (butlerRole.waiting ? 1 : 0);
  const runSum: number = running + (butlerRole.running ? 1 : 0);
  const cnt: React.ReactNode = waitSum
    ? <em className="a-cnt wait" title={`${waiting} 等你 · ${stopped} 停住了${stuck ? ` · ${stuck} 可能卡住` : ''}`}>{waitSum}</em>
    : runSum
      ? <em className="a-cnt run" title={`${runSum} 在做`}>{runSum}</em>
      : butlerUnread > 0
        ? <em className="a-cnt unread" data-testid="side-butler-unread" title={`管家对话 ${butlerUnread} 条未读`}>{butlerUnread > 99 ? '99+' : butlerUnread}</em>
        : null;
  const butlerIp = intentProps('/butler');
  return (
    <div
      className={`a-grp a-butler-grp${show ? ' open' : ''}${looseDropOver ? ' drag-into' : ''}`}
      id="side-topics"
      data-testid="side-butler-group"
    >
      <div
        className={`a-grph a-butler-grph${on ? ' on' : ''}${showLooseDrop ? ' can-drop-loose' : ''}${looseDropOver ? ' drag-over' : ''}${moreOpen ? ' menu-open' : ''}`}
        data-glide-row=""
        onDragOver={showLooseDrop ? (e: React.DragEvent) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
          onHoverLoose();
        } : undefined}
        onDrop={showLooseDrop ? (e: React.DragEvent) => {
          e.preventDefault();
          e.stopPropagation();
          onDropLoose();
        } : undefined}
        onContextMenu={(e: React.MouseEvent) => onButlerMenu(e, { scoped, onToggleScope: onToggleScope ? () => onToggleScope('butler') : undefined })}
      >
        <button type="button" className="a-chev" aria-label={show ? '收起管家话题' : '展开管家话题'} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link
          to="/butler"
          className={`a-gname${on ? ' on' : ''}`}
          title="管家（一对一对话与直管独立话题）"
          data-testid="nav-butler"
          {...butlerIp}
          onClick={(e: React.MouseEvent) => {
            markPendingPreview({ type: 'butler', key: 'butler' });
            butlerIp.onClick(e);
          }}
          onDoubleClick={() => {
            openWorkTabPermanent({ type: 'butler', key: 'butler' });
          }}
        >
          <span className="a-project-avatar" title={butlerBusy ? `管家 · ${toneWord(butlerRole.tone)}` : '管家'}>
            <RoleAvatar name="butler" />
            {butlerBusy ? <i className={`tone-${butlerRole.tone}`} /> : null}
          </span>
          <span className="a-gtitle">管家</span>
        </Link>
        {showLooseDrop ? (
          <span
            className={`a-loose-pill${looseDropOver ? ' drag-over' : ''}`}
            data-testid="side-loose-dropzone"
          >
            移出专项
          </span>
        ) : (
          <>
            {cnt}
            <span className="a-gacts">
              {launchOn ? (
                <Link
                  to="/new"
                  className="a-addb"
                  aria-label="在管家下开新话题"
                  title="在管家下开新话题"
                  data-testid="side-butler-new-btn"
                  {...intentProps('/new')}
                >
                  <Plus aria-hidden="true" />
                </Link>
              ) : null}
              <button
                type="button"
                className="a-moreb"
                aria-label="管家更多操作"
                title="更多操作"
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                data-testid="side-butler-more-btn"
                onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                  onButlerMenu(e, { scoped, onToggleScope: onToggleScope ? () => onToggleScope('butler') : undefined, anchor: e.currentTarget, triggerId: rid });
                }}
              >
                <MoreHorizontal aria-hidden="true" />
              </button>
            </span>
          </>
        )}
      </div>
      {show ? (
        <div className="a-grpb" data-testid="side-butler-topics">
          <TopicZoneCtx.Provider value={looseZone}>
            <GroupTopicList
              ordered={sourceTopics}
              hotKeys={hotKeys}
              stoppedKeys={stoppedKeys}
              retiredStoppedKeys={retiredStoppedKeys}
              activeTopicKey={activeTopicKey}
              retainedKeys={retainedKeys}
              canPin={canPin}
              filtering={filtering}
              activeOnly={activeOnly}
              ascending={topicSort === 'number_asc'}
              extraShown={extraShown}
              onExpand={onExpand}
              onOpenHistory={() => openQuickSwitch('butler')}
              revealCalm={revealCalm}
              onRevealCalm={() => setRevealCalm(true)}
              onHideCalm={() => setRevealCalm(false)}
            />
          </TopicZoneCtx.Provider>
        </div>
      ) : null}
    </div>
  );
});

/** 「群聊」一节的一个群：与管家和专项共用同一套分组展开规则 */
const ChatGroup = React.memo(function ChatGroup({
  g, stoppedKeys, retiredStoppedKeys, qKeys, topicSort, onGroup = false, activeTopicKey = '', retainedKeys,
  filtering = false, filteredTopics, activeOnly = false, foldSignal, onOpenChange,
}: {
  g: SideGroup;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys?: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  topicSort: SideTopicSort;
  onGroup?: boolean;
  activeTopicKey?: string;
  retainedKeys?: ReadonlySet<string>;
  filtering?: boolean;
  filteredTopics?: SnapshotTopic[];
  activeOnly?: boolean;
  foldSignal?: FoldSignal;
  onOpenChange?: (open: boolean) => void;
}) {
  const canPin: boolean = useContext(SideCapsCtx).canPin;
  const to: string = groupTo(g.key);
  const sourceTopics: SnapshotTopic[] = filteredTopics ?? g.topics;
  const attention: boolean = g.waiting > 0 || g.stopped > 0 || g.running > 0;
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref(`grp.c.${g.key}`, '');
    return saved ? saved === '1' : attention;
  });
  const [extraShown, setExtraShown] = useState<number>(0);
  const [revealCalm, setRevealCalm] = useState<boolean>(false);
  const [lastFoldSeq, setLastFoldSeq] = useState<number>(foldSignal?.seq ?? 0);
  if (foldSignal && foldSignal.seq !== lastFoldSeq) {
    setLastFoldSeq(foldSignal.seq);
    const nextOpen: boolean = foldSignal.open;
    if (open !== nextOpen) setOpen(nextOpen);
    if (!nextOpen && extraShown !== 0) setExtraShown(0);
  }
  const [wasSort, setWasSort] = useState<SideTopicSort>(topicSort);
  if (wasSort !== topicSort) {
    setWasSort(topicSort);
    if (extraShown !== 0) setExtraShown(0);
  }
  const [wasActiveOnly, setWasActiveOnly] = useState<boolean>(activeOnly);
  if (wasActiveOnly !== activeOnly) {
    setWasActiveOnly(activeOnly);
    if (revealCalm) setRevealCalm(false);
  }
  const here: string = onGroup ? to : activeTopicKey;
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = filtering ? true : open;
  const alertStopped = useMemo<ReadonlySet<string>>(
    () => (show ? activeStoppedKeys(stoppedKeys, retiredStoppedKeys) : EMPTY_STRING_SET),
    [show, stoppedKeys, retiredStoppedKeys],
  );
  const hotKeys = useMemo<ReadonlySet<string>>(() => {
    if (!show) return EMPTY_STRING_SET;
    const keys = new Set<string>();
    for (const t of sourceTopics) {
      if (isLiveTopic(t, alertStopped, qKeys, true, retiredStoppedKeys)) keys.add(t.key);
    }
    return keys;
  }, [show, sourceTopics, alertStopped, qKeys, retiredStoppedKeys]);
  const ordered = useMemo<readonly SnapshotTopic[]>(() => {
    if (!show) return EMPTY_TOPICS;
    return sortSideTopics(sourceTopics, topicSort, { stoppedKeys: alertStopped, retiredStoppedKeys, qKeys });
  }, [show, sourceTopics, topicSort, alertStopped, retiredStoppedKeys, qKeys]);
  const c = groupCount(g);
  const toggle = (): void => {
    const next: boolean = !show;
    setPref(`grp.c.${g.key}`, next ? '1' : '0');
    setOpen(next);
    onOpenChange?.(next);
  };
  return (
    <div className={`a-grp a-chat${show ? ' open' : ''}`}>
      <div className={`a-grph${onGroup ? ' on' : ''}`} data-glide-row="">
        <button type="button" className="a-chev" aria-label={show ? `收起 ${g.name}` : `展开 ${g.name}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link to={to} className={`a-gname${onGroup ? ' on' : ''}`} title={`${g.name}${g.left ? '（机器人已不在群里）' : ''}`} {...intentProps(to)}>
          <span className="a-gav" aria-hidden="true">#</span>
          <span className="a-gtitle">{g.name}{g.left ? '（已退群）' : ''}</span>
        </Link>
        {c ? <em className={`a-cnt ${c.loud ? 'wait' : 'run'}`} title={`${g.waiting} 等你 · ${g.stopped} 停住了 · ${g.running} 在做`}>{c.n}</em> : null}
      </div>
      {show ? (
        <div className="a-grpb">
          <GroupTopicList
            ordered={ordered}
            hotKeys={hotKeys}
            stoppedKeys={stoppedKeys}
            retiredStoppedKeys={retiredStoppedKeys}
            activeTopicKey={activeTopicKey}
            retainedKeys={retainedKeys}
            canPin={canPin}
            filtering={filtering}
            activeOnly={activeOnly}
            ascending={topicSort === 'number_asc'}
            extraShown={extraShown}
            onExpand={setExtraShown}
            revealCalm={revealCalm}
            onRevealCalm={() => setRevealCalm(true)}
            onHideCalm={() => setRevealCalm(false)}
          />
        </div>
      ) : null}
    </div>
  );
});

/** 最近话题先画 LOOSE_PAGE 个，滚到离底部不到 LOOSE_AHEAD 像素时再画 LOOSE_PAGE 个（数据都在快照里，只是少画些行） */
const LOOSE_PAGE = 50;

const LOOSE_AHEAD = 320;

/** 最近话题的底部：滚到附近自动接着往下画；也是个按钮（键盘、或浏览器没有 IntersectionObserver 时点它） */
const LoadMore: React.FC<{ root: React.RefObject<HTMLDivElement>; at: number; left: number; onMore: () => void }> = ({ root, at, left, onMore }) => {
  const ref = React.useRef<HTMLButtonElement>(null);
  const more = React.useRef<() => void>(onMore);
  more.current = onMore;
  useEffect(() => {
    const el: HTMLButtonElement | null = ref.current;
    if (!el || typeof IntersectionObserver === 'undefined') return undefined;
    // 每画完一页换一个观察者：刚开始观察时会先回调一次，画完它还在视野里（屏幕高、行少）就接着画，直到填满
    const io = new IntersectionObserver(
      (es: IntersectionObserverEntry[]) => {
        if (es.some((e: IntersectionObserverEntry) => e.isIntersecting)) more.current();
      },
      { root: root.current, rootMargin: `0px 0px ${LOOSE_AHEAD}px 0px` },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [root, at]);
  return (
    <button ref={ref} type="button" className="a-more a-loadmore" onClick={onMore}>
      <LogoSpace />
      还有 {left} 个
    </button>
  );
};

const SideSearch = React.memo(function SideSearch({ mini, value, onChange, scopeMeta, onClearScope }: {
  mini: boolean;
  value: string;
  onChange: (v: string) => void;
  scopeMeta: ScopeMeta | null;
  onClearScope: () => void;
}) {
  const nav = useNavigate();
  const loc = useLocation();
  const qc = useQueryClient();
  const ref = React.useRef<HTMLInputElement>(null);
  const composing = React.useRef<boolean>(false);
  const [raw, setRaw] = useState<string>(value);
  useEffect(() => {
    if (!composing.current) setRaw(value);
  }, [value]);
  // 输入的是 T 号、近期快照或全部话题索引里有这个话题：回车直接打开它（O(1) 直达，不常驻订阅全量快照，并遵守当前作用域与共享索引缓存）
  const directKey = (q: string): string | undefined => {
    const n: number | null = topicNumberOf(q);
    if (n === null) return undefined;
    const data: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
    const idx = data ? getSearchIndex(data.topics, data.projects, openQuestionKeys(data)) : null;
    if (idx) {
      const hit: SnapshotTopic | undefined = idx.byNumber.get(n)?.topic;
      if (hit) {
        if (scopeMeta && !topicInScope(hit, scopeMeta.scope, idx.projectIds)) return undefined;
        return hit.key;
      }
    }
    const oldKey: string | undefined = useTopicIndexStore.getState().byNumber.get(n);
    if (!oldKey) return undefined;
    if (scopeMeta) {
      const row: TopicCatalogRow | undefined = useCatalogStore.getState().rows.find((r: TopicCatalogRow) => r.key === oldKey);
      if (!row || !olderInScope({ chat: row.chat, project_key: row.project_key }, scopeMeta.scope, idx?.projectIds ?? new Set())) {
        return undefined;
      }
    }
    return oldKey;
  };
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  // ⌘K 是全站的快速切换（QuickSwitch.tsx）；这个框只在侧栏里即时筛
  if (mini) {
    return (
      <button type="button" className="search" aria-label="快速切换" title={mac ? '快速切换（⌘K）' : '快速切换（Ctrl+K）'} onClick={() => openQuickSwitch()} style={{ justifyContent: 'center', padding: 0, cursor: 'pointer' }}>
        <Search />
      </button>
    );
  }
  const clear = (): void => {
    composing.current = false;
    setRaw('');
    onChange('');
  };
  return (
    <label className={`search${scopeMeta ? ' has-scope' : ''}`}>
      <Search />
      {scopeMeta ? (
        <span className="s1-scope-chip" data-testid="side-scope-chip">
          {scopeMeta.avatar ? <RoleAvatar name={scopeMeta.avatar} size={14} /> : null}
          <span className="s1-scope-chip-t">{scopeMeta.label}</span>
          <button
            type="button"
            className="s1-scope-chip-x"
            aria-label={`取消筛选 ${scopeMeta.label}`}
            onClick={(e: React.MouseEvent) => {
              e.preventDefault();
              e.stopPropagation();
              onClearScope();
              ref.current?.focus();
            }}
          >
            <X aria-hidden="true" />
          </button>
        </span>
      ) : null}
      <input
        ref={ref}
        value={raw}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={(e: React.CompositionEvent<HTMLInputElement>) => {
          composing.current = false;
          const v: string = e.currentTarget.value;
          setRaw(v);
          onChange(v);
        }}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
          const v: string = e.target.value;
          setRaw(v);
          if (!composing.current) onChange(v);
        }}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Backspace' && !raw && scopeMeta) {
            e.preventDefault();
            onClearScope();
            return;
          }
          if (e.key === 'Escape' && (raw || value || scopeMeta)) {
            e.preventDefault();
            if (raw || value) clear();
            else onClearScope();
            return;
          }
          if (e.key !== 'Enter' || e.nativeEvent.isComposing || composing.current) return;
          const q: string = raw.trim();
          const hitKey: string | undefined = directKey(q);
          if (hitKey) {
            e.preventDefault();
            clear();
            nav(`/topics/${encodeURIComponent(hitKey)}`);
          } else if (q) {
            nav(buildSearchPageUrl(q, scopeMeta ? { scope: scopeMeta.scope } : undefined), { replace: loc.pathname === '/search' });
          }
        }}
        placeholder={scopeMeta ? '筛组内话题…' : '筛专项或话题'}
        aria-label="搜索"
        style={{ flex: '1 1 0%', width: 0, minWidth: 44, background: 'transparent', border: 0, outline: 0, color: 'var(--t1)', font: 'inherit' }}
      />
      {raw ? (
        <button type="button" className="s1-sclr" aria-label="清空搜索" onClick={clear}>
          <X aria-hidden="true" />
        </button>
      ) : !scopeMeta ? (
        <button
          type="button"
          className="kbd-btn"
          data-testid="side-quick-switch-btn"
          onClick={(e: React.MouseEvent) => {
            e.preventDefault();
            e.stopPropagation();
            openQuickSwitch();
          }}
          title="快速切换：搜全部话题、专项与对话正文"
          aria-label="打开快速切换"
        >
          <span className="kbd">{mac ? '⌘K' : 'Ctrl+K'}</span>
        </button>
      ) : null}
    </label>
  );
});

/** 搜索框右侧单图标「负责人范围筛选器」（Base UI Menu）：按负责人原地聚焦单组，不切二层侧栏 */
const SideScopeMenu: React.FC<{
  scope: QuickScope;
  hasButler: boolean;
  butlerCount: number;
  live: readonly SideProject[];
  old: readonly SideProject[];
  onPick: (next: QuickScope) => void;
}> = ({ scope, hasButler, butlerCount, live, old, onPick }) => {
  const [open, setOpen] = useState<boolean>(false);

  const choose = (next: QuickScope): void => {
    onPick(next);
    setOpen(false);
  };

  return (
    <>
      <RouteCloseGuard open={open} onClose={() => setOpen(false)} />
      <Menu open={open} onOpenChange={setOpen}>
        <MenuTrigger
          render={
            <button
              type="button"
              className={`s1-scope-btn${scope !== 'all' || open ? ' on' : ''}`}
              aria-label="按负责人筛选侧栏范围"
              title={scope !== 'all' ? '已限定负责人范围（点此切换或恢复全部）' : '按负责人筛选侧栏'}
              data-testid="side-scope-btn"
            >
              <Filter aria-hidden="true" />
            </button>
          }
        />
        <MenuContent align="end" side="bottom" sideOffset={6} className="w-[240px] max-h-[360px] overflow-y-auto side-scope-pop" data-testid="side-scope-menu" aria-label="按负责人筛选">
          <MenuGroup>
            <MenuLabel>按负责人筛选</MenuLabel>
            <MenuRadioGroup value={scope} onValueChange={(v) => choose(v as QuickScope)}>
              <MenuRadioItem value="all" className="side-scope-opt" data-testid="side-scope-opt-all">
                <span className="side-scope-row">
                  <span className="side-scope-name">全部负责人</span>
                </span>
              </MenuRadioItem>
              {hasButler ? (
                <MenuRadioItem value="butler" className="side-scope-opt" data-testid="side-scope-opt-butler">
                  <span className="side-scope-row">
                    <RoleAvatar name="butler" size={16} />
                    <span className="side-scope-name">管家</span>
                    <em className="side-scope-cnt">{butlerCount}</em>
                  </span>
                </MenuRadioItem>
              ) : null}
              {live.map((x: SideProject) => (
                <MenuRadioItem key={x.p.key} value={x.p.key} className="side-scope-opt" data-testid={`side-scope-opt-${x.p.key}`}>
                  <span className="side-scope-row">
                    <RoleAvatar name={x.p.avatar} size={16} />
                    <span className="side-scope-name">{x.p.title}</span>
                    <em className="side-scope-cnt">{x.topics.length}</em>
                  </span>
                </MenuRadioItem>
              ))}
              {old.length ? (
                <>
                  <MenuSeparator />
                  <MenuLabel>更早的专项</MenuLabel>
                  {old.map((x: SideProject) => (
                    <MenuRadioItem key={x.p.key} value={x.p.key} className="side-scope-opt" data-testid={`side-scope-opt-${x.p.key}`}>
                      <span className="side-scope-row">
                        <RoleAvatar name={x.p.avatar} size={16} />
                        <span className="side-scope-name">{x.p.title}</span>
                        <em className="side-scope-cnt">{x.topics.length}</em>
                      </span>
                    </MenuRadioItem>
                  ))}
                </>
              ) : null}
            </MenuRadioGroup>
          </MenuGroup>
        </MenuContent>
      </Menu>
    </>
  );
};

/** 同步点：at 不给时读 lib/syncMeta.ts（只有同步时刻变了它才重画，不带着整份快照）；冷启缓存态（live=false）只画不报警 */
export const SyncDot: React.FC<{ at?: string | null }> = ({ at: given }) => {
  const live: boolean = useSnapshotLive();
  const stored: string | null = useSyncedAt();
  const at: string | null | undefined = given === undefined ? stored : given;
  useTick(15000);
  if (!live) return null;
  const age: number | null = ageMs(at);
  const fresh: boolean = age !== null && age <= 180000;
  return <i className="sync" title={at ? `最后同步 ${at}` : '还没同步'} style={fresh ? undefined : { background: 'var(--stop)', animation: 'none' }} />;
};

/** v42：搜索框下的一行：某个来源额度见底或有号要重新登录；Covey 认 quota_refresh 操作才去取条目；没有就是空串，什么都不画 */
function useQuotaCapsule(): { capsule: string; held: string } {
  const settings = useSettings();
  const ops: readonly string[] | undefined = settings.data?.data?.ops;
  const on: boolean = canDo(ops, 'quota_refresh');
  const q = useQuota(on);
  const capsule: string = selectQuotaCapsule(ops, q.data);
  // 额度晚到时这一行插在导航上面，把整个侧栏往下推一截（T1253，看板首屏位移）：上次在这台浏览器上见过胶囊，就先按上次那句占着位置（看不见），
  // 取回来再换成真的；上次没有就照旧不占（多数时候额度没见底，不为它留空）
  const settled: boolean = (!!settings.data && !on) || q.isFetched || q.isError;
  const [held] = useState<string>(() => pref(QCAP_KEY, ''));
  useEffect(() => {
    if (settled) setPref(QCAP_KEY, capsule);
  }, [settled, capsule]);
  return { capsule, held: settled ? '' : held };
}
/** 上次见到的额度胶囊那句话（没有是空串），冷启时先按它占位置 */
const QCAP_KEY = 'side.qcap';

/** 筛选条旁的轻量话题排序按钮与浮层菜单（Base UI Menu）：支持四档排序与可选清除专项手排顺序 */
const SideSortMenu: React.FC<{
  sort: SideTopicSort;
  manualProjectCount: number;
  onPick: (next: SideTopicSort) => void;
  onClearManual: () => void;
}> = ({ sort, manualProjectCount, onPick, onClearManual }) => {
  const [open, setOpen] = useState<boolean>(false);
  const cur: SideTopicSortOption = sideTopicSortOption(sort);

  return (
    <>
      <RouteCloseGuard open={open} onClose={() => setOpen(false)} />
      <Menu open={open} onOpenChange={setOpen}>
        <MenuTrigger
          render={
            <button
              type="button"
              className={`qf-btn qf-sort${sort !== DEFAULT_SIDE_TOPIC_SORT || open ? ' on' : ''}`}
              aria-label={`侧边栏排序：${cur.label}`}
              title={`话题排序：${cur.label}（点此切换）`}
              data-testid="side-sort-btn"
            >
              <ArrowUpDown className="qf-sort-ic" aria-hidden="true" />
              <span className="qf-sort-tx">{cur.shortLabel}</span>
            </button>
          }
        />
        <MenuContent align="end" side="bottom" sideOffset={6} className="w-[224px] side-sort-pop" data-testid="side-sort-menu" aria-label="侧栏话题排序">
          <MenuGroup>
            <MenuLabel>话题排序</MenuLabel>
            <MenuRadioGroup
              value={sort}
              onValueChange={(v) => {
                onPick(v as SideTopicSort);
                setOpen(false);
              }}
            >
              {SIDE_TOPIC_SORT_OPTIONS.map((opt: SideTopicSortOption) => (
                <MenuRadioItem key={opt.key} value={opt.key} className="side-sort-opt flex-col items-start gap-0.5 py-1.5" data-testid={`side-sort-opt-${opt.key}`}>
                  <span className="text-[13px] font-medium text-ink">{opt.label}</span>
                  <span className="text-[11px] text-ink-3">{opt.desc}</span>
                </MenuRadioItem>
              ))}
            </MenuRadioGroup>
          </MenuGroup>
          {manualProjectCount > 0 ? (
            <>
              <MenuSeparator />
              <MenuItem
                className="side-sort-reset flex-col items-start gap-0.5 py-1.5"
                data-testid="side-sort-clear-manual"
                onClick={() => {
                  onClearManual();
                  setOpen(false);
                }}
              >
                <span className="inline-flex items-center gap-1.5 text-[13px] font-medium text-ink">
                  <RotateCcw aria-hidden="true" />
                  清除专项手排顺序
                </span>
                <span className="text-[11px] text-ink-3">
                  {sort === 'status'
                    ? `当前 ${manualProjectCount} 个专项有手排顺序`
                    : `暂存 ${manualProjectCount} 个专项，切回状态恢复`}
                </span>
              </MenuItem>
            </>
          ) : null}
        </MenuContent>
      </Menu>
    </>
  );
};

const Sidebar: React.FC<{ mini: boolean; narrowOpen?: boolean; splitMini?: boolean; noteAutoMini?: boolean; onToggle: () => void }> = React.memo(function Sidebar({ mini, narrowOpen = false, splitMini = false, noteAutoMini = false, onToggle }) {
  const qc = useQueryClient();
  const pend = usePending();
  const pending: number = pend.total;
  // 只订阅原始快照，由悬停冻结持有后再经共享缓存做唯一一遍乐观叠加（避免双重 overlaySnapshot）
  const fresh: SnapshotResponse | undefined = useRawSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const [, setRetainRev] = useState<number>(0);
  const retainCtrlRef = useRef<RetainController | null>(null);
  if (!retainCtrlRef.current) {
    retainCtrlRef.current = createRetainController(() => {
      // 鼠标移出侧栏或空闲到期收起暂留行时，主动清掉侧栏短静默，确保整组齐步平滑 FLIP
      clearHoldStill(SIDEBAR_FLIP_SCOPE);
      setRetainRev((n: number) => n + 1);
    });
  }
  const onHoldRelease = useCallback((): void => {
    retainCtrlRef.current?.release();
  }, []);
  const hold = useHeld(fresh, onHoldRelease);
  const snapOps = useSnapshotOps();
  const rawActionCaps: ActionCaps = useActionCaps();
  const actionCaps: ActionCaps = useMemo<ActionCaps>(
    () => ({
      canPin: rawActionCaps.canPin,
      canRename: rawActionCaps.canRename,
      canProjectRename: rawActionCaps.canProjectRename,
      canProjectAvatar: rawActionCaps.canProjectAvatar,
      canMove: rawActionCaps.canMove,
      canLaunch: rawActionCaps.canLaunch,
      canProjectNew: rawActionCaps.canProjectNew,
    }),
    [
      rawActionCaps.canPin,
      rawActionCaps.canRename,
      rawActionCaps.canProjectRename,
      rawActionCaps.canProjectAvatar,
      rawActionCaps.canMove,
      rawActionCaps.canLaunch,
      rawActionCaps.canProjectNew,
    ],
  );
  const canPin: boolean = actionCaps.canPin;
  const canMoveTopic: boolean = actionCaps.canMove;
  const pinTopic = usePinTopic();
  const sideOrder = useSideOrder();
  const topicSort: SideTopicSort = useSideTopicSort();
  const finePointer: boolean = useMemo(() => isFinePointer(), []);
  const dragEnabled: boolean = !mini && finePointer;
  const zoneDrop = useZoneDropState();
  const data = useMemo(
    () => cachedOverlaySnapshot(hold.view, snapOps),
    [hold.view, snapOps],
  );
  const flip = useFlip<HTMLDivElement>(SIDEBAR_FLIP_SELECTOR, true, SIDEBAR_FLIP_SCOPE);
  const loc = useLocation();
  const activeTopicKey: string = activeTopicKeyOf(loc.pathname);
  const retainedTopicKeys: ReadonlySet<string> = retainCtrlRef.current.sync(activeTopicKey, hold.isHolding());
  const [shown, setShown] = useState<number>(LOOSE_PAGE);
  const [treeQuery, setTreeQuery] = useState<string>('');
  const [activeOnly, setActiveOnly] = useState<boolean>(false);
  const [scope, setScope] = useState<QuickScope>('all');
  const [foldSignal, setFoldSignal] = useState<FoldSignal>({ seq: 0, open: true });
  const [, setFoldTick] = useState<number>(0);
  const scroller = React.useRef<HTMLDivElement>(null);
  const attachScroller = React.useCallback((el: HTMLDivElement | null): void => {
    scroller.current = el;
    flip(el);
  }, [flip]);
  const clearRetainedNow = useCallback((): void => {
    if (retainCtrlRef.current?.clearSilent()) setRetainRev((n: number) => n + 1);
  }, []);
  const onSideScrollClickCapture = useCallback((e: React.MouseEvent<HTMLDivElement>): void => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    const target = e.target as Element | null;
    const btn: Element | null = target?.closest('button') ?? null;
    if (btn) {
      holdStill(SIDEBAR_CLICK_STILL_MS, SIDEBAR_FLIP_SCOPE);
      if (btn.matches('[data-testid="side-group-hide-calm"], [data-testid="side-group-collapse"]')) {
        clearRetainedNow();
      }
      return;
    }
    const link: Element | null = target?.closest('a[href]') ?? null;
    if (!link) return;
    const topicKey: string = link.closest('.a-tpw[data-topic-key]')?.getAttribute('data-topic-key') ?? '';
    if (topicKey) retainCtrlRef.current?.pinPending(topicKey);
  }, [clearRetainedNow]);
  const setActiveOnlyStill = useCallback((next: boolean | ((cur: boolean) => boolean)): void => {
    clearRetainedNow();
    holdStill(SIDEBAR_CLICK_STILL_MS, SIDEBAR_FLIP_SCOPE);
    setActiveOnly(next);
  }, [clearRetainedNow]);
  const setScopeStill = useCallback((next: QuickScope): void => {
    clearRetainedNow();
    holdStill(SIDEBAR_CLICK_STILL_MS, SIDEBAR_FLIP_SCOPE);
    setScope(next);
  }, [clearRetainedNow]);
  const setTreeQueryStill = useCallback((next: string): void => {
    clearRetainedNow();
    holdStill(SIDEBAR_CLICK_STILL_MS, SIDEBAR_FLIP_SCOPE);
    setTreeQuery(next);
  }, [clearRetainedNow]);
  const launchCfg = useSettings().data?.data?.launch;
  const launchOn: boolean = !!launchCfg;
  const canProjectNew: boolean = launchOn && Boolean(launchCfg?.supports_project);
  const [butlerExtra, setButlerExtra] = useState<number>(0);
  const upMark: string = useUpgradeMark();
  const { capsule, held } = useQuotaCapsule();
  const { data: tidy } = useTidy();
  const catalogRows: readonly TopicCatalogRow[] = useCatalogStore((s) => s.rows);
  const tidyOn: boolean = !!tidy;
  // 独立分钟时钟：不再跟随每次 data 轮询变动强推全树重算
  const now: number = useTick(60_000);
  const [unOpen, setUnOpen] = useState<boolean>(false);
  const [unShown, setUnShown] = useState<number>(LOOSE_PAGE);
  const [unWas, setUnWas] = useState<string>('');
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [oldWas, setOldWas] = useState<string>('');
  const [groupsOpen, setGroupsOpen] = useState<boolean>(() => pref('grp.chats', '0') === '1');
  const [groupsWas, setGroupsWas] = useState<string>('');
  const stoppedSeen = useStoppedSeenMap();
  const settingsHref: string = settingsTo(pend.memory, pend.workspace, mini ? upMark : '');
  const view = useMemo(() => (data ? sideView(data, now, tidy, snapLive) : null), [data, now, tidy, snapLive]);
  const side = useMemo(
    () => (view ? applySideStoppedRetire(view, now, snapLive, stoppedSeen) : null),
    [view, now, snapLive, stoppedSeen],
  );
  const sideTopicByKey = side?.topicByKey;
  // 按归属分组索引当前悬停暂留的静默话题，未暂留的分组拿到稳定常量保持 React.memo 命中
  const retainedGroups = useMemo(() => {
    if (retainedTopicKeys.size === 0 || !sideTopicByKey) {
      return EMPTY_RETAINED_GROUPS;
    }
    const byProject = new Map<string, Set<string>>();
    const byChat = new Map<string, Set<string>>();
    let butler: Set<string> | undefined;
    for (const k of retainedTopicKeys) {
      const t: SnapshotTopic | undefined = sideTopicByKey.get(k);
      if (!t) continue;
      if (t.project_key) {
        let s: Set<string> | undefined = byProject.get(t.project_key);
        if (!s) {
          s = new Set<string>();
          byProject.set(t.project_key, s);
        }
        s.add(k);
      } else if (t.chat?.key) {
        let s: Set<string> | undefined = byChat.get(t.chat.key);
        if (!s) {
          s = new Set<string>();
          byChat.set(t.chat.key, s);
        }
        s.add(k);
      } else {
        if (!butler) butler = new Set<string>();
        butler.add(k);
      }
    }
    return {
      byProject: byProject as ReadonlyMap<string, ReadonlySet<string>>,
      byChat: byChat as ReadonlyMap<string, ReadonlySet<string>>,
      butler: butler as ReadonlySet<string> | undefined,
    };
  }, [retainedTopicKeys, sideTopicByKey]);
  // 打开某个失败话题时自动登记其当前失败签名，使其在侧栏静默退入普通区并保留重跑入口
  useEffect(() => {
    if (!view) return;
    const key: string = activeTopicKeyOf(loc.pathname);
    if (!key || !view.stoppedKeys.has(key)) return;
    const hit = view.topicByKey.get(key);
    if (hit) markStoppedTopicSeen(hit.key, stoppedFailureSig(hit));
  }, [loc.pathname, view]);
  const viewLive: SideProject[] | undefined = view?.live;
  const sideLive: SideProject[] | undefined = side?.live;
  const hasRetiredStopped: boolean = Boolean(side?.retiredStoppedKeys.size);
  const live = useMemo(
    () => (view && side
      ? (!hasRetiredStopped
          ? applySavedOrder(view.live, (x: SideProject) => x.p.key, sideOrder.projects, { newFirst: true })
          : applySavedOrder(side.live, (x: SideProject) => x.p.key, sideOrder.projects, { newFirst: true }))
      : EMPTY_SIDE_PROJECTS),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [viewLive, sideLive, hasRetiredStopped, sideOrder.projects],
  );
  const needHumanSig: string = useBrowserNeedHumanSig();
  const needHumanKeys = useMemo<ReadonlySet<string>>(
    () => (needHumanSig ? new Set<string>(needHumanSig.split('\u001e')) : EMPTY_STRING_SET),
    [needHumanSig],
  );
  const projectByKey: ReadonlyMap<string, SnapshotProject> = projectMapOf(data?.projects);
  const prevWaitingRef = useRef<SnapshotTopic[]>(EMPTY_TOPICS_MUT);
  const waitingItems = useMemo<SnapshotTopic[]>(() => {
    const next: SnapshotTopic[] = data && side
      ? selectSideWaitingTopics(side.a.waiting, data.topics, needHumanKeys, side.alertStoppedKeys)
      : EMPTY_TOPICS_MUT;
    const prev: SnapshotTopic[] = prevWaitingRef.current;
    if (prev.length === next.length && prev.every((t: SnapshotTopic, i: number) => t === next[i])) {
      return prev;
    }
    prevWaitingRef.current = next;
    return next;
  }, [data, side, needHumanKeys]);
  const waitingKeySet = useMemo<ReadonlySet<string>>(
    () => (waitingItems.length ? new Set<string>(waitingItems.map((t: SnapshotTopic) => t.key)) : EMPTY_STRING_SET),
    [waitingItems],
  );
  const waitingProjectKeySet = useMemo<ReadonlySet<string>>(() => {
    if (waitingItems.length === 0) return EMPTY_STRING_SET;
    const out = new Set<string>();
    for (const t of waitingItems) {
      if (isLeadTopic(t) && t.project_key) out.add(t.project_key);
    }
    return out.size ? out : EMPTY_STRING_SET;
  }, [waitingItems]);
  const hasWaitingButler: boolean = useMemo(
    () => waitingItems.some((t: SnapshotTopic) => t.kind === 'butler'),
    [waitingItems],
  );
  const miniHotOnes = useMemo<SnapshotTopic[]>(
    () => (side
      ? selectMiniHotTopics(side.topics, side.hot, {
          waitingKeys: waitingKeySet,
          stoppedKeys: side.stoppedKeys,
          qKeys: side.qKeys,
          live: snapLive,
        })
      : EMPTY_TOPICS_MUT),
    [side, waitingKeySet, snapLive],
  );
  const sidePins = side?.pins;
  const pins = useMemo(
    () => (sidePins ? applySavedOrder(sidePins, (t: SnapshotTopic) => t.key, sideOrder.pins) : EMPTY_TOPICS_MUT),
    [sidePins, sideOrder.pins],
  );
  const pinnedKeySet = useMemo<ReadonlySet<string>>(
    () => (pins.length ? new Set<string>(pins.map((t: SnapshotTopic) => t.key)) : EMPTY_STRING_SET),
    [pins],
  );
  const sideLooseMain = side?.looseMain;
  const sideLooseUnnumbered = side?.looseUnnumbered;
  const sideAlertStoppedKeys = side?.alertStoppedKeys;
  const sideRetiredStoppedKeys = side?.retiredStoppedKeys;
  const sideQKeys = side?.qKeys;
  const numbered = useMemo(
    () => (sideLooseMain && sideAlertStoppedKeys && sideRetiredStoppedKeys && sideQKeys
      ? sortSideTopics(sideLooseMain, topicSort, {
          stoppedKeys: sideAlertStoppedKeys,
          retiredStoppedKeys: sideRetiredStoppedKeys,
          qKeys: sideQKeys,
          now,
          live: snapLive,
        })
      : EMPTY_TOPICS_MUT),
    [sideLooseMain, sideAlertStoppedKeys, sideRetiredStoppedKeys, sideQKeys, topicSort, now, snapLive],
  );
  const unnumbered = useMemo(
    () => (sideLooseUnnumbered && sideAlertStoppedKeys && sideRetiredStoppedKeys && sideQKeys && (unOpen || treeQuery.trim().length > 0)
      ? sortSideTopics(sideLooseUnnumbered, topicSort, {
          stoppedKeys: sideAlertStoppedKeys,
          retiredStoppedKeys: sideRetiredStoppedKeys,
          qKeys: sideQKeys,
          now,
          live: snapLive,
        })
      : (sideLooseUnnumbered ?? EMPTY_TOPICS_MUT)),
    [sideLooseUnnumbered, sideAlertStoppedKeys, sideRetiredStoppedKeys, sideQKeys, unOpen, treeQuery, topicSort, now, snapLive],
  );
  const toggleScope = useCallback((target: QuickScope): void => {
    clearRetainedNow();
    holdStill(SIDEBAR_CLICK_STILL_MS, SIDEBAR_FLIP_SCOPE);
    setScope((cur: QuickScope) => (cur === target ? 'all' : target));
  }, [clearRetainedNow]);
  const onGroupOpenChange = useCallback((): void => {
    setFoldTick((n: number) => n + 1);
  }, []);
  const pickSort = (next: SideTopicSort): void => {
    if (next === topicSort) return;
    clearRetainedNow();
    holdStill(300, SIDEBAR_FLIP_SCOPE);
    saveTopicSort(next);
    setShown(LOOSE_PAGE);
    setButlerExtra(0);
  };
  const clearManualOrders = (): void => {
    holdStill(300);
    clearTopicOrders();
  };

  // 最新数据放进 ref，保证 SideDragCtx 动作对象在整个生命周期里引用恒定，不击穿 TopicRow 的 React.memo
  const dragDepsRef = useRef({
    qc,
    canPin,
    canMoveTopic,
    pinTopic,
    live,
    visibleProjectKeys: [] as string[],
    pins,
    groups: side?.groups ?? EMPTY_SIDE_PROJECTS,
    topics: side?.topics ?? EMPTY_TOPICS_MUT,
    stoppedKeys: side?.stoppedKeys ?? EMPTY_STRING_SET,
    qKeys: side?.qKeys ?? EMPTY_STRING_SET,
    topicOrder: sideOrder.topics,
    topicSort,
  });
  dragDepsRef.current = {
    qc,
    canPin,
    canMoveTopic,
    pinTopic,
    live,
    visibleProjectKeys: live.map((x: SideProject) => x.p.key),
    pins,
    groups: side?.groups ?? EMPTY_SIDE_PROJECTS,
    topics: side?.topics ?? EMPTY_TOPICS_MUT,
    stoppedKeys: side?.stoppedKeys ?? EMPTY_STRING_SET,
    qKeys: side?.qKeys ?? EMPTY_STRING_SET,
    topicOrder: sideOrder.topics,
    topicSort,
  };

  const dragActions = useMemo<SideDragActions>(() => {
    const clear = (): void => setDragSnap({ item: null, topic: null, over: null });
    const sourceProjectOf = (src: SnapshotTopic): SnapshotProject | undefined => (
      src.project_key ? dragDepsRef.current.groups.find((g: SideProject) => g.p.key === src.project_key)?.p : undefined
    );
    const canMoveFromSource = (src: SnapshotTopic | null): boolean => {
      if (!src || !src.project_key) return true;
      const srcProj: SnapshotProject | undefined = sourceProjectOf(src);
      return !srcProj || selectProjectStatus(srcProj).canCreateTopic;
    };
    const canDropIntoProject = (projectKey: string): boolean => {
      const d = dragDepsRef.current;
      const src: SnapshotTopic | null = dragSnap.topic;
      if (!d.canMoveTopic || !src || src.kind !== 'topic' || src.chat || src.outside || !topicAllows(src, 'topic_move')) return false;
      if (!canMoveFromSource(src)) return false;
      if ((src.project_key || null) === projectKey) return false;
      const grp: SideProject | undefined = d.groups.find((g: SideProject) => g.p.key === projectKey);
      if (!grp) return false;
      return selectProjectStatus(grp.p).canCreateTopic;
    };
    const projectOrderedKeys = (projectKey: string): string[] => {
      const d = dragDepsRef.current;
      const grp: SideProject | undefined = d.groups.find((g: SideProject) => g.p.key === projectKey);
      if (!grp) return [];
      const hot = (t: SnapshotTopic): boolean => isLiveTopic(t, d.stoppedKeys, d.qKeys);
      const sortCtx = { stoppedKeys: d.stoppedKeys, qKeys: d.qKeys };
      const hotTopics: SnapshotTopic[] = sortSideTopics(grp.topics.filter(hot), 'status', sortCtx);
      const calmTopics: SnapshotTopic[] = sortSideTopics(grp.topics.filter((t: SnapshotTopic) => !hot(t)), 'status', sortCtx);
      return [...hotTopics, ...applySavedOrder(calmTopics, (t: SnapshotTopic) => t.key, d.topicOrder[projectKey], { newFirst: true })].map((t: SnapshotTopic) => t.key);
    };
    return {
      getItem: () => dragSnap.item,
      getTopic: () => dragSnap.topic,
      canMoveTopic: () => dragDepsRef.current.canMoveTopic,
      canMoveFromSource,
      canDropIntoProject,
      canReorderProject: () => dragDepsRef.current.topicSort === 'status',
      resolveProjectEdge: (targetKey: string, clientY: number, headerRect: { top: number; height: number }): DropEdge | null => {
        const cur: SideDragItem | null = dragSnap.item;
        if (!cur || cur.kind !== 'project') return null;
        return resolveProjectDropEdge(dragDepsRef.current.visibleProjectKeys, cur.key, targetKey, clientY, headerRect);
      },
      begin: (item: SideDragItem, topic?: SnapshotTopic | null) => {
        setDragSnap({ item, topic: topic ?? null, over: null });
      },
      hover: (target: SideDropTarget | null) => {
        setDragSnap({ item: dragSnap.item, topic: dragSnap.topic, over: target });
      },
      end: clear,
      dropOnProject: (targetKey: string, edge: DropEdge) => {
        const cur: SideDragItem | null = dragSnap.item;
        if (cur?.kind === 'project') {
          const d = dragDepsRef.current;
          holdStill(250, SIDEBAR_FLIP_SCOPE);
          saveProjectOrder(reorderKeys(d.live.map((x: SideProject) => x.p.key), cur.key, targetKey, edge));
        }
        clear();
      },
      dropTopicIntoProject: (targetProject: SnapshotProject): boolean => {
        const cur: SideDragItem | null = dragSnap.item;
        const d = dragDepsRef.current;
        let moved = false;
        if (cur?.kind === 'topic' && canDropIntoProject(targetProject.key)) {
          const src: SnapshotTopic | undefined = dragSnap.topic ?? d.topics.find((t: SnapshotTopic) => t.key === cur.key);
          if (src) moved = moveTopicToProject(d.qc, src, targetProject.key, targetProject.title, sourceProjectOf(src));
        }
        clear();
        return moved;
      },
      dropOnTopic: (targetTopic: SnapshotTopic, targetZone: TopicZoneInfo, edge: DropEdge) => {
        const cur: SideDragItem | null = dragSnap.item;
        const d = dragDepsRef.current;
        if (cur?.kind === 'topic') {
          const src: SnapshotTopic | undefined = dragSnap.topic ?? d.topics.find((t: SnapshotTopic) => t.key === cur.key);
          if (cur.zone === targetZone.zone) {
            if (targetZone.zone === 'pinned') {
              savePinOrder(reorderKeys(d.pins.map((t: SnapshotTopic) => t.key), cur.key, targetTopic.key, edge));
            } else if (targetZone.zone === 'project' && targetZone.projectKey && cur.projectKey === targetZone.projectKey) {
              if (d.topicSort === 'status') {
                saveTopicOrder(targetZone.projectKey, reorderKeys(projectOrderedKeys(targetZone.projectKey), cur.key, targetTopic.key, edge));
              }
            } else if (targetZone.zone === 'project' && targetZone.projectKey && canDropIntoProject(targetZone.projectKey) && src) {
              const targetGrp: SideProject | undefined = d.groups.find((g: SideProject) => g.p.key === targetZone.projectKey);
              if (targetGrp && moveTopicToProject(d.qc, src, targetGrp.p.key, targetGrp.p.title, sourceProjectOf(src))) {
                if (d.topicOrder[targetGrp.p.key]?.length) {
                  const nextKeys: string[] = [...projectOrderedKeys(targetGrp.p.key).filter((k: string) => k !== src.key), src.key];
                  saveTopicOrder(targetGrp.p.key, reorderKeys(nextKeys, src.key, targetTopic.key, edge));
                }
              }
            }
          } else if (targetZone.zone === 'pinned' && src && d.canPin && topicAllows(src, 'topic_pin')) {
            if (!isPinned(src)) d.pinTopic(src, true);
            const pinKeys: string[] = d.pins.map((t: SnapshotTopic) => t.key);
            const withNew: string[] = pinKeys.includes(src.key) ? pinKeys : [...pinKeys, src.key];
            savePinOrder(reorderKeys(withNew, src.key, targetTopic.key, edge));
          } else if (targetZone.zone === 'project' && targetZone.projectKey && canDropIntoProject(targetZone.projectKey) && src) {
            const targetGrp: SideProject | undefined = d.groups.find((g: SideProject) => g.p.key === targetZone.projectKey);
            if (targetGrp && moveTopicToProject(d.qc, src, targetGrp.p.key, targetGrp.p.title, sourceProjectOf(src))) {
              if (d.topicOrder[targetGrp.p.key]?.length) {
                const nextKeys: string[] = [...projectOrderedKeys(targetGrp.p.key).filter((k: string) => k !== src.key), src.key];
                saveTopicOrder(targetGrp.p.key, reorderKeys(nextKeys, src.key, targetTopic.key, edge));
              }
            }
          } else if (targetZone.zone === 'loose' && src?.project_key && !src.chat && !src.outside && topicAllows(src, 'topic_move') && d.canMoveTopic) {
            moveTopicToProject(d.qc, src, null, undefined, sourceProjectOf(src));
          }
        }
        clear();
      },
      dropOnPinZone: () => {
        const cur: SideDragItem | null = dragSnap.item;
        const d = dragDepsRef.current;
        if (cur?.kind === 'topic' && cur.zone !== 'pinned' && d.canPin) {
          const src: SnapshotTopic | undefined = dragSnap.topic ?? d.topics.find((t: SnapshotTopic) => t.key === cur.key);
          if (src && !isPinned(src) && topicAllows(src, 'topic_pin')) d.pinTopic(src, true);
        }
        clear();
      },
      dropOnLooseZone: () => {
        const cur: SideDragItem | null = dragSnap.item;
        const d = dragDepsRef.current;
        if (cur?.kind === 'topic' && d.canMoveTopic) {
          const src: SnapshotTopic | undefined = dragSnap.topic ?? d.topics.find((t: SnapshotTopic) => t.key === cur.key);
          if (src && src.project_key && !src.chat && !src.outside && topicAllows(src, 'topic_move')) {
            moveTopicToProject(d.qc, src, null, undefined, sourceProjectOf(src));
          }
        }
        clear();
      },
    };
  }, []);

  const looseZone = useMemo<TopicZoneInfo>(() => ({ zone: 'loose', draggable: dragEnabled }), [dragEnabled]);
  const onHoverLoose = useCallback((): void => {
    dragActions.hover({ kind: 'loosezone', key: 'loose' });
  }, [dragActions]);

  // 侧栏收起/禁拖或卸载时立即清零拖拽态（覆盖 880–1199px 拖入分屏自动收起侧栏导致拖拽源脱离文档树、漏发冒泡 dragend）
  useEffect(() => {
    if (!dragEnabled) {
      dragActions.end();
      setPendingHtmlDrag(null);
      setSplitDrag(null);
    }
  }, [dragEnabled, dragActions]);
  useEffect(() => {
    const clearStaleDrag = (): void => {
      if (!dragActions.getItem()) return;
      dragActions.end();
      setPendingHtmlDrag(null);
      setSplitDrag(null);
    };
    window.addEventListener('dragend', clearStaleDrag);
    window.addEventListener('pointerdown', clearStaleDrag, true);
    return () => {
      window.removeEventListener('dragend', clearStaleDrag);
      window.removeEventListener('pointerdown', clearStaleDrag, true);
      dragActions.end();
      setPendingHtmlDrag(null);
      setSplitDrag(null);
    };
  }, [dragActions]);

  if (!data || !side) return null;
  const { topics, topicByKey, qKeys, logoChars, act, stoppedKeys, retiredStoppedKeys, alertStoppedKeys, running, groups, old, hot, looseHot, looseHotKeys, looseWaiting, looseStopped, looseStuck, looseRunning, chats } = side;
  const butlerTopic: SnapshotTopic | undefined = data.butler_key ? topicMapOf(data.topics).get(data.butler_key) : undefined;
  const draggedSrcProj: SnapshotProject | undefined = zoneDrop.topic?.project_key
    ? projectByKey.get(zoneDrop.topic.project_key)
    : undefined;
  const showLooseDrop: boolean = dragEnabled
    && canMoveTopic
    && zoneDrop.kind === 'topic'
    && !!zoneDrop.topic?.project_key
    && !zoneDrop.topic.chat
    && !zoneDrop.topic.outside
    && topicAllows(zoneDrop.topic, 'topic_move')
    && (!draggedSrcProj || selectProjectStatus(draggedSrcProj).canCreateTopic);
  const shownN: number = topicSort === 'status' ? Math.max(shown, looseHot.length) : shown;
  const activeProjectKey: string = activeProjectKeyOf(loc.pathname);
  const activeGroupKey: string = activeGroupKeyOf(loc.pathname, loc.search);
  const onButlerRoute: boolean = loc.pathname === '/butler';
  const activeTopicObj: SnapshotTopic | undefined = activeTopicKey ? topicByKey.get(activeTopicKey) : undefined;
  const activeTopicProjectKey: string = activeTopicObj?.project_key ?? '';
  const activeTopicChatKey: string = activeTopicObj?.chat?.key ?? '';
  const activeTopicInButler: boolean = Boolean(activeTopicObj) && !activeTopicProjectKey && !activeTopicChatKey;
  const isOn = (t: SnapshotTopic): boolean => t.key === activeTopicKey;
  const isKeptTopic = (t: SnapshotTopic): boolean => t.key === activeTopicKey || retainedTopicKeys.has(t.key);
  const unActive: string = activeTopicKey && side.looseUnnumbered.some((t: SnapshotTopic) => t.key === activeTopicKey) ? activeTopicKey : '';
  if (unActive !== unWas) {
    setUnWas(unActive);
    if (unActive && !unOpen) setUnOpen(true);
  }
  const inProject = (x: SideProject): boolean => (
    activeProjectKey === x.p.key
    || activeTopicProjectKey === x.p.key
    || retainedGroups.byProject.has(x.p.key)
  );
  const oldHere: string = old.find(inProject)?.p.key ?? '';
  if (oldHere !== oldWas) {
    setOldWas(oldHere);
    if (oldHere && !oldOpen) setOldOpen(true);
  }
  const toggleOld = (): void => {
    setPref('grp.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  const chatHere: string = activeTopicChatKey
    ? (chats.find((g: SideGroup) => g.key === activeTopicChatKey)?.key ?? '')
    : '';
  if (chatHere !== groupsWas) {
    setGroupsWas(chatHere);
    if (chatHere && !groupsOpen) setGroupsOpen(true);
  }
  const toggleGroups = (): void => {
    setPref('grp.chats', groupsOpen ? '0' : '1');
    setGroupsOpen(!groupsOpen);
  };

  // 若选中的负责人已不存在（比如刚删或取消），自动回到全部
  const scopedProject: SideProject | undefined = scope !== 'all' && scope !== 'butler'
    ? groups.find((x: SideProject) => x.p.key === scope)
    : undefined;
  const effectiveScope: QuickScope = scope === 'butler'
    ? (data.butler_key ? 'butler' : 'all')
    : scope !== 'all'
      ? (scopedProject ? scope : 'all')
      : 'all';
  const scopeMeta: ScopeMeta | null = effectiveScope === 'butler'
    ? { scope: 'butler', label: '管家', avatar: 'butler' }
    : scopedProject
      ? { scope: scopedProject.p.key, label: scopedProject.p.title, avatar: scopedProject.p.avatar }
      : null;
  const butlerPrefOpen: boolean = pref('grp.__butler__', '') !== '0';
  const livePrefOpen: boolean = live.some((x: SideProject) => {
    const saved: string = pref(`grp.${x.p.key}`, '');
    const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.stuck > 0 || x.running > 0 || isHalted(x.p);
    return saved ? saved === '1' : attention;
  });
  const chatPrefOpen: boolean = chats.some((g: SideGroup) => {
    const saved: string = pref(`grp.c.${g.key}`, '');
    const attention: boolean = g.waiting > 0 || g.stopped > 0 || g.running > 0;
    return saved ? saved === '1' : attention;
  });
  const allCollapsed: boolean = (!data.butler_key || !butlerPrefOpen) && !livePrefOpen && !chatPrefOpen && !oldOpen;
  const toggleFoldAll = (): void => {
    const nextOpen: boolean = allCollapsed;
    clearRetainedNow();
    holdStill(250, SIDEBAR_FLIP_SCOPE);
    setPref('grp.__butler__', nextOpen ? '1' : '0');
    for (const x of live) setPref(`grp.${x.p.key}`, nextOpen ? '1' : '0');
    for (const g of chats) setPref(`grp.c.${g.key}`, nextOpen ? '1' : '0');
    if (!nextOpen) {
      for (const x of old) setPref(`grp.${x.p.key}`, '0');
      setPref('grp.old', '0');
      setOldOpen(false);
      setButlerExtra(0);
    }
    setFoldSignal((s: FoldSignal) => ({ seq: s.seq + 1, open: nextOpen }));
    setFoldTick((n: number) => n + 1);
  };
  // 专项一览（含历史专项）的入口：搜索时的「专项」小节和平时的「对话」小节标题行都放这一个
  const allProjectsLink: React.ReactNode = (
    <Link to="/projects" className="a-sec-act" title="全部专项（含历史专项）" aria-label="全部专项" data-testid="side-projects-all-link">
      <FolderKanban aria-hidden="true" />
    </Link>
  );

  // 当前作用域下的活跃总数（显示在「只看活跃 N」按钮上，纳入有待答或运行中的专项负责人）
  const liveTopicCount: number = countScopeLive({
    scope: effectiveScope,
    looseLive: looseHotKeys.size,
    allTopicLive: topics.filter(hot).length,
    projects: groups.map((x: SideProject) => ({
      key: x.p.key,
      topicLive: x.topics.filter(hot).length,
      leadLive: x.leadLive,
    })),
  });

  const kw: string = treeQuery.trim();
  const sideTerms: SearchTerm[] = searchTerms(treeQuery);
  const sideTermCompacts: string[] = sideTerms.map((t: SearchTerm) => compactSearchText(t.text));
  const filtering: boolean = sideTerms.length > 0;
  const sideSearchIndex = filtering ? getSearchIndex(data.topics, data.projects, qKeys) : null;
  const matchStatus = (t: SnapshotTopic): boolean => (!activeOnly || hot(t));
  const topicMatchTier = (t: SnapshotTopic): number => (
    sideSearchIndex ? matchSidebarTopicTier(sideSearchIndex, t, sideTerms, sideTermCompacts) : 0
  );
  // 单遍过滤并按命中分档稳定排序：每个话题只算一次 tier，避免 filter + sort 重复打分
  const filterAndSortKids = (list: readonly SnapshotTopic[], checkStatus: boolean): SnapshotTopic[] => {
    const ranked: Array<{ t: SnapshotTopic; tier: number; idx: number }> = [];
    for (let i = 0; i < list.length; i += 1) {
      const t: SnapshotTopic = list[i];
      if (checkStatus && !matchStatus(t)) continue;
      const tier: number = topicMatchTier(t);
      if (tier >= 0) ranked.push({ t, tier, idx: i });
    }
    if (ranked.length > 1) ranked.sort((a, b) => a.tier - b.tier || a.idx - b.idx);
    return ranked.map((x) => x.t);
  };

  const allowButler: boolean = Boolean(data.butler_key) && (effectiveScope === 'all' || effectiveScope === 'butler');
  const allowProject = (key: string): boolean => effectiveScope === 'all' || effectiveScope === key;
  const allowChats: boolean = effectiveScope === 'all';

  const projMatch = (p: SnapshotProject): boolean => (
    filtering ? matchSidebarProject(p, sideTerms) : false
  );
  const chatNameMatch = (name: string): boolean => {
    if (!filtering || sideTerms.some((x: SearchTerm) => x.code)) return false;
    const low: string = name.toLowerCase();
    return sideTerms.every((x: SearchTerm) => termMatchQuality(x.text, low) >= 0);
  };
  // 文字搜索过滤后的专项树、群聊与独立话题：共用 searchIndex 拆词、topic_gist/工程字段与容错匹配；搜到历史专项时穿透「只看活跃」
  const filteredLive = filtering
    ? live
        .filter((x: SideProject) => allowProject(x.p.key))
        .map((x: SideProject) => ({
          x,
          kids: filterAndSortKids(x.topics, true),
          projHit: projMatch(x.p),
        }))
        .filter((it) => it.kids.length > 0 || it.projHit)
    : null;
  const filteredOld = filtering
    ? old
        .filter((x: SideProject) => allowProject(x.p.key))
        .map((x: SideProject) => ({
          x,
          kids: filterAndSortKids(x.topics, false),
          projHit: projMatch(x.p),
        }))
        .filter((it) => it.kids.length > 0 || it.projHit)
    : null;
  const filteredChats = filtering && allowChats
    ? chats
        .map((g: SideGroup) => ({ g, kids: filterAndSortKids(g.topics, true), grpHit: chatNameMatch(g.name) }))
        .filter((it) => it.kids.length > 0 || (!activeOnly && it.grpHit))
    : null;
  const filteredLoose: SnapshotTopic[] = filtering && (effectiveScope === 'all' || effectiveScope === 'butler')
    ? filterAndSortKids(
        sortSideTopics([...numbered, ...unnumbered], topicSort, { stoppedKeys: alertStoppedKeys, retiredStoppedKeys, qKeys }),
        true,
      )
    : [];
  const filteredOlder: TopicCatalogRow[] = filtering && !activeOnly && catalogRows.length > 0
    ? matchCatalogTopics(catalogRows, new Set<string>(topics.map((t: SnapshotTopic) => t.key)), treeQuery, {
        projectKey: effectiveScope === 'all' ? null : effectiveScope === 'butler' ? '__loose__' : effectiveScope,
        excludeGroups: effectiveScope === 'butler',
        projectTitles: new Map<string, string>(data.projects.map((p: SnapshotProject) => [p.key, p.title])),
        limit: 20,
      })
    : [];
  const filteredEmpty: boolean = filtering && !(filteredLive?.length || filteredOld?.length || filteredChats?.length || filteredLoose.length || filteredOlder.length);

  // 非搜索态下按负责人范围与「只看活跃」决定哪些分组可见（当前打开与悬停暂留的会话保底露出）
  const butlerHasActive: boolean = looseHotKeys.size > 0
    || selectRoleActivity(butlerTopic, { qKeys, live: snapLive }).live
    || loc.pathname === '/butler'
    || numbered.some(isKeptTopic);
  const showButlerInTree: boolean = allowButler && (!activeOnly || effectiveScope === 'butler' || butlerHasActive);
  const showProjectInTree = (x: SideProject): boolean => (
    allowProject(x.p.key)
    && (!activeOnly || effectiveScope === x.p.key || x.topics.some(hot) || x.leadLive || isHalted(x.p) || inProject(x))
  );
  // 「对话 N」数的是下面真画出来的管家和活跃专项：开了「只看活跃」藏起来的不算，和「普通话题 N」一个口径
  const shownGroups: number = live.filter(showProjectInTree).length + (showButlerInTree ? 1 : 0);
  dragDepsRef.current.visibleProjectKeys = live.filter(showProjectInTree).map((x: SideProject) => x.p.key);
  const showChatInTree = (g: SideGroup): boolean => (
    allowChats
    && (!activeOnly || g.topics.some(hot) || g.topics.some(isKeptTopic))
  );
  const scopedOldProject: SideProject | undefined = scopedProject && old.some((x: SideProject) => x.p.key === scopedProject.p.key)
    ? scopedProject
    : undefined;
  const historyProjects: SideProject[] = effectiveScope === 'all' ? old : [];
  const showOldSection: boolean = historyProjects.length > 0;
  const visibleLooseNoButler: SnapshotTopic[] = !data.butler_key && effectiveScope === 'all'
    ? (activeOnly ? numbered.filter((t: SnapshotTopic) => hot(t) || isKeptTopic(t)) : numbered)
    : [];
  const activeOnlyEmpty: boolean = !filtering && activeOnly
    && !(effectiveScope === 'all' && waitingItems.length > 0)
    && !showButlerInTree
    && !live.some(showProjectInTree)
    && !scopedOldProject
    && !oldHere
    && !chats.some(showChatInTree)
    && visibleLooseNoButler.length === 0;

  const onAsideDragStart = (e: React.DragEvent<HTMLElement>): void => {
    const srcEl = e.target as Element | null;
    const a: HTMLAnchorElement | null = srcEl?.closest<HTMLAnchorElement>('a[href]')
      ?? srcEl?.querySelector<HTMLAnchorElement>('a.a-gname[href], a.a-tp[href], a[href]')
      ?? null;
    if (!a) return;
    try {
      const u = new URL(a.href, window.location.href);
      const m = /(\/(?:topics\/[^/]+|projects\/[^/]+(?:\/.*)?|apps\/[^/]+\/[^/]+(?:\/.*)?|docs\/(?:note\/(?:topic|project)\/[^/]+|artifact\/[^/]+\/[^/]+\/[^/]+)|browser\/[^/]+|butler|activity))$/u.exec(u.pathname);
      const pathname: string = m ? m[1] : (u.pathname === '/' ? '/' : u.pathname);
      const target = parsePaneTarget(pathname, u.search);
      if (!target) return;
      const label: string = (a.getAttribute('title') || a.textContent || pathname).trim().split('\n')[0].slice(0, 48);
      setPendingHtmlDrag({ target, label });
      e.dataTransfer.setData('application/x-covey-pane', JSON.stringify(target));
    } catch {
      /* 忽略非站内链接 */
    }
  };

  const onAsideDragOver = (e: React.DragEvent<HTMLElement>): void => {
    hold.bind.onDragOver();
    if (!e.defaultPrevented && dragActions.getItem()) {
      dragActions.hover(null);
    }
  };

  const onAsideDragLeave = (e: React.DragEvent<HTMLElement>): void => {
    if (!dragActions.getItem()) return;
    const rel = e.relatedTarget as Node | null;
    if (!rel || !e.currentTarget.contains(rel)) {
      dragActions.hover(null);
    }
  };

  const onAsideDragEnd = (): void => {
    dragActions.end();
    setPendingHtmlDrag(null);
    setSplitDrag(null);
  };

  return (
    <aside
      className={`side a-side${mini ? ' mini' : ''}${splitMini ? ' split-mini' : ''}${narrowOpen ? ' narrow-open' : ''}`}
      data-note-auto-mini={noteAutoMini ? '1' : undefined}
      {...hold.bind}
      style={{ '--tw': logoChars } as React.CSSProperties}
      onDragStart={onAsideDragStart}
      onDragOver={onAsideDragOver}
      onDragLeave={onAsideDragLeave}
      onDragEnd={onAsideDragEnd}
    >
      <div className="brand">
        <img className="logo" src={brandMark} alt="Covey" width={24} height={24} />
        {mini ? null : (
          <>
            <span className="name">Covey</span>
            {snapLive ? <SyncDot /> : null}
            <span className="sp" />
          </>
        )}
        <button
          type="button"
          className="side-toggle"
          aria-label={mini ? '展开侧栏' : '收起侧栏'}
          aria-expanded={!mini}
          title={`${mini ? '展开侧栏' : '收起侧栏'} (${isMacPlatform() ? '⌘B' : 'Ctrl+B'})`}
          data-testid="side-collapse-btn"
          onClick={onToggle}
        >
          {mini ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
        </button>
      </div>
      {!mini ? (
        <div className="qf-bar" role="group" aria-label="视图筛选" data-testid="side-quick-filters">
          <div className="qf-seg" role="group" aria-label="全部与只看活跃切换">
            <button
              type="button"
              className={`qf-btn${!activeOnly ? ' on' : ''}`}
              aria-pressed={!activeOnly}
              data-testid="side-filter-all"
              onClick={() => setActiveOnlyStill(false)}
            >
              <span>全部</span>
            </button>
            <button
              type="button"
              className={`qf-btn${activeOnly ? ' on' : ''}`}
              aria-pressed={activeOnly}
              data-testid="side-filter-active"
              title="隐藏已读完结话题和静默分组，只看此刻要处理的活话题"
              onClick={() => setActiveOnlyStill((v: boolean) => !v)}
            >
              <span>只看活跃</span>
              <span className="qf-n">{liveTopicCount}</span>
            </button>
          </div>
          <SideSortMenu
            sort={topicSort}
            manualProjectCount={Object.keys(sideOrder.topics).length}
            onPick={pickSort}
            onClearManual={clearManualOrders}
          />
        </div>
      ) : null}
      {mini ? (
        <SideSearch mini value={treeQuery} onChange={setTreeQueryStill} scopeMeta={null} onClearScope={() => setScopeStill('all')} />
      ) : (
        <div className="side-search-row">
          <SideSearch
            mini={false}
            value={treeQuery}
            onChange={setTreeQueryStill}
            scopeMeta={scopeMeta}
            onClearScope={() => setScopeStill('all')}
          />
          {data.butler_key || groups.length > 0 ? (
            <SideScopeMenu
              scope={effectiveScope}
              hasButler={Boolean(data.butler_key)}
              butlerCount={numbered.length}
              live={live}
              old={old}
              onPick={setScopeStill}
            />
          ) : null}
        </div>
      )}
      {!capsule && held && !mini ? (
        <div className="qcap" aria-hidden="true" style={{ visibility: 'hidden' }}><i /><span>{held}</span><ChevronRight aria-hidden="true" /></div>
      ) : null}
      {capsule && !mini ? (
        <Link to="/settings/quota" className="qcap" title="账号与额度">
          <i />
          <span>{capsule.split(' · ').map((part: string, i: number) => (i ? <React.Fragment key={i}> · <span className="qcap-w">{part}</span></React.Fragment> : part))}</span>
          <ChevronRight aria-hidden="true" />
        </Link>
      ) : null}
      {capsule && mini ? (
        <Link to="/settings/quota" className="qcap-mini" title={capsule} aria-label={capsule}>
          <Gauge aria-hidden="true" />
          <i aria-hidden="true" />
        </Link>
      ) : null}
      <div
        ref={attachScroller}
        className="side-scroll"
        style={{ overflowY: 'auto', flex: 1, minHeight: 0 }}
        onClickCapture={onSideScrollClickCapture}
        onClick={(e: React.MouseEvent) => e.stopPropagation()}
      >
        <SideCapsCtx.Provider value={actionCaps}>
        <SideScrollerCtx.Provider value={scroller}>
        <GlideMenu>
          <div className="side-primary-nav">
            <SideBoard mini={mini} act={act} running={running} />
            <SideActivity mini={mini} unread={data.room_unread?.activity ?? 0} />
            <SideApps mini={mini} />
            {mini && data.butler_key ? <SideHall mini={mini} butlerTopic={butlerTopic} qKeys={qKeys} snapLive={snapLive} launchOn={launchOn} /> : null}
            {launchOn && !data.butler_key ? <SideNew mini={mini} /> : null}
          </div>
          {mini ? (
            <MiniTopics hotOnes={miniHotOnes} pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} />
          ) : filtering ? (
            <>
              {allowButler && filteredLoose.length ? (
                <ButlerGroup
                  butlerTopic={butlerTopic}
                  butlerUnread={data.room_unread?.butler ?? 0}
                  numbered={numbered}
                  hotKeys={looseHotKeys}
                  stoppedKeys={stoppedKeys}
                  retiredStoppedKeys={retiredStoppedKeys}
                  qKeys={qKeys}
                  snapLive={snapLive}
                  waiting={looseWaiting}
                  stopped={looseStopped}
                  stuck={looseStuck}
                  running={looseRunning}
                  onButler={onButlerRoute}
                  activeTopicKey={activeTopicInButler ? activeTopicKey : ''}
                  retainedKeys={retainedGroups.butler}
                  launchOn={launchOn}
                  canPin={canPin}
                  looseZone={looseZone}
                  showLooseDrop={false}
                  looseDropOver={false}
                  onHoverLoose={NOOP}
                  onDropLoose={NOOP}
                  extraShown={butlerExtra}
                  onExpand={setButlerExtra}
                  topicSort={topicSort}
                  filtering
                  filteredTopics={filteredLoose}
                  scoped={effectiveScope === 'butler'}
                  onToggleScope={toggleScope}
                />
              ) : null}
              {filteredLive?.length || filteredOld?.length ? (
                <div className="sec" id="side-projects">
                  <span className="a-sec-t">专项<b className="a-secn">{(filteredLive?.length ?? 0) + (filteredOld?.length ?? 0)}</b></span>
                  <span className="a-sec-r">{allProjectsLink}</span>
                </div>
              ) : null}
              {filteredLive?.map(({ x, kids }) => (
                <ProjectGroup key={x.p.key} x={x} leadUnread={data.room_unread?.[`lead:${x.p.key}`] ?? 0} stoppedKeys={stoppedKeys} retiredStoppedKeys={retiredStoppedKeys} qKeys={qKeys} topicSort={topicSort} onProject={activeProjectKey === x.p.key} activeTopicKey={activeTopicProjectKey === x.p.key ? activeTopicKey : ''} filtering filteredTopics={kids} canNew={canProjectNew} scoped={effectiveScope === x.p.key} onToggleScope={toggleScope} />
              ))}
              {filteredOld?.map(({ x, kids }) => (
                <ProjectGroup key={x.p.key} x={x} leadUnread={data.room_unread?.[`lead:${x.p.key}`] ?? 0} stoppedKeys={stoppedKeys} retiredStoppedKeys={retiredStoppedKeys} qKeys={qKeys} topicSort={topicSort} onProject={activeProjectKey === x.p.key} activeTopicKey={activeTopicProjectKey === x.p.key ? activeTopicKey : ''} filtering filteredTopics={kids} canNew={canProjectNew} scoped={effectiveScope === x.p.key} onToggleScope={toggleScope} />
              ))}
              {!data.butler_key && filteredLoose.length ? (
                <>
                  <div className="sec a-sech" id="side-topics">
                    <span>普通话题 <b className="a-secn">{filteredLoose.length}</b></span>
                  </div>
                  {filteredLoose.length >= SIDE_TOPIC_VIRTUAL_MIN ? (
                    <VirtualRows
                      items={filteredLoose}
                      scroller={scroller}
                      min={SIDE_TOPIC_VIRTUAL_MIN}
                      overscan={8}
                      gap={1}
                      estimate={() => 32}
                      keyOf={(t: SnapshotTopic) => t.key}
                      row={(t: SnapshotTopic, _i: number, p: RowProps | null) => (
                        <TopicRow rowRef={p?.ref} dataIndex={p?.['data-index']} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} retiredStopped={retiredStoppedKeys.has(t.key)} pin={canPin} />
                      )}
                    />
                  ) : (
                    filteredLoose.map((t: SnapshotTopic) => (
                      <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} retiredStopped={retiredStoppedKeys.has(t.key)} pin={canPin} />
                    ))
                  )}
                </>
              ) : null}
              {filteredChats?.length ? (
                <div className="sec" id="side-groups">
                  <span>群聊</span>
                  <span>{filteredChats.length}</span>
                </div>
              ) : null}
              {filteredChats?.map(({ g, kids }) => (
                <ChatGroup key={g.key} g={g} stoppedKeys={stoppedKeys} retiredStoppedKeys={retiredStoppedKeys} qKeys={qKeys} topicSort={topicSort} onGroup={activeGroupKey === g.key} activeTopicKey={activeTopicChatKey === g.key ? activeTopicKey : ''} filtering filteredTopics={kids} />
              ))}
              {filteredOlder.map((r: TopicCatalogRow) => (
                <Link
                  key={`older:${r.key}`}
                  to={`/topics/${encodeURIComponent(r.key)}`}
                  data-glide-row=""
                  data-testid="side-older-topic-hit"
                  className={`a-tp is-calm${r.key === activeTopicKey ? ' on' : ''}`}
                  title={r.number ? `T${r.number} ${r.title}` : r.title}
                  state={{ topicHint: { number: r.number, title: r.title } }}
                  data-topic-number={r.number ? String(r.number) : undefined}
                  data-topic-title={r.title || undefined}
                  onClick={() => rememberTopicHint(r.key, { number: r.number, title: r.title })}
                >
                  <TopicLogo n={r.number} tone="done" />
                  <span className="a-tt">{r.title}</span>
                  {r.at ? <RelTime at={r.at} /> : null}
                </Link>
              ))}
              {filteredEmpty ? (
                <div className="s1-tree-empty">
                  <span>没有匹配的话题或专项</span>
                  <button type="button" className="btn sm" onClick={() => { setActiveOnlyStill(false); setScopeStill('all'); setTreeQueryStill(''); }}>清空筛选</button>
                </div>
              ) : null}
              {kw ? (
                <Link
                  to={effectiveScope !== 'all'
                    ? `/search?q=${encodeURIComponent(kw)}&scope=${encodeURIComponent(effectiveScope)}`
                    : `/search?q=${encodeURIComponent(kw)}`}
                  className="s1-fullsearch"
                >
                  <Search aria-hidden="true" />
                  <span>全站搜索对话与记忆 “{kw}”</span>
                </Link>
              ) : null}
            </>
          ) : (
            <SideDragCtx.Provider value={dragActions}>
              {effectiveScope === 'all' ? (
                <>
                  {waitingItems.length ? (
                    <WaitingGroup
                      items={waitingItems}
                      projectByKey={projectByKey}
                      activeTopicKey={waitingKeySet.has(activeTopicKey) ? activeTopicKey : ''}
                      activeProjectKey={waitingProjectKeySet.has(activeProjectKey) ? activeProjectKey : ''}
                      onButler={hasWaitingButler && onButlerRoute}
                      canPin={canPin}
                    />
                  ) : null}
                  {pins.length ? <PinnedGroup pins={pins} activeTopicKey={pinnedKeySet.has(activeTopicKey) ? activeTopicKey : ''} stoppedKeys={stoppedKeys} dragEnabled={dragEnabled} /> : dragEnabled && zoneDrop.kind === 'topic' && canPin ? (
                    <div className="a-pin-drop-float">
                      <div
                        className={`a-pin-drop${zoneDrop.overKind === 'pinzone' ? ' drag-over' : ''}`}
                        data-testid="side-pin-dropzone"
                        onDragOver={(e: React.DragEvent) => {
                          e.preventDefault();
                          e.dataTransfer.dropEffect = 'move';
                          dragActions.hover({ kind: 'pinzone', key: 'pinned' });
                        }}
                        onDrop={(e: React.DragEvent) => {
                          e.preventDefault();
                          e.stopPropagation();
                          dragActions.dropOnPinZone();
                        }}
                      >
                        拖到这里置顶
                      </div>
                    </div>
                  ) : null}
                </>
              ) : null}
              {showButlerInTree || groups.length || tidyOn || effectiveScope !== 'all' ? (
                <div className="sec" id="side-projects">
                  {effectiveScope !== 'all' ? (
                    <>
                      <span>已筛选负责人</span>
                      <button
                        type="button"
                        className="a-sec-reset"
                        data-testid="side-scope-reset"
                        onClick={() => setScopeStill('all')}
                      >
                        恢复全部
                      </button>
                    </>
                  ) : (
                    <>
                      {/* 标题和计数在左，跟「置顶」「普通话题」同一种写法；右边三个同尺寸的图标按钮，名字和用途写在悬停提示里 */}
                      <span className="a-sec-t" title="管家和活跃专项">
                        对话
                        {shownGroups ? <b className="a-secn">{shownGroups}</b> : null}
                      </span>
                      <span className="a-sec-r">
                        {allProjectsLink}
                        {tidyOn ? <TidyButton icon /> : null}
                        {data.butler_key || live.length > 0 ? (
                          <button
                            type="button"
                            className="a-sec-act"
                            aria-label={allCollapsed ? '全部展开' : '全部折叠'}
                            title={allCollapsed ? '全部展开' : '全部折叠'}
                            data-testid="side-collapse-all-btn"
                            onClick={toggleFoldAll}
                          >
                            {allCollapsed ? <ChevronsUpDown aria-hidden="true" /> : <ChevronsDownUp aria-hidden="true" />}
                          </button>
                        ) : null}
                      </span>
                    </>
                  )}
                </div>
              ) : null}
              {showButlerInTree ? (
                <ButlerGroup
                  butlerTopic={butlerTopic}
                  butlerUnread={data.room_unread?.butler ?? 0}
                  numbered={numbered}
                  hotKeys={looseHotKeys}
                  stoppedKeys={stoppedKeys}
                  retiredStoppedKeys={retiredStoppedKeys}
                  qKeys={qKeys}
                  snapLive={snapLive}
                  waiting={looseWaiting}
                  stopped={looseStopped}
                  stuck={looseStuck}
                  running={looseRunning}
                  onButler={onButlerRoute}
                  activeTopicKey={activeTopicInButler ? activeTopicKey : ''}
                  retainedKeys={retainedGroups.butler}
                  launchOn={launchOn}
                  canPin={canPin}
                  looseZone={looseZone}
                  showLooseDrop={showLooseDrop}
                  looseDropOver={showLooseDrop && zoneDrop.overKind === 'loosezone'}
                  onHoverLoose={onHoverLoose}
                  onDropLoose={dragActions.dropOnLooseZone}
                  extraShown={butlerExtra}
                  onExpand={setButlerExtra}
                  topicSort={topicSort}
                  activeOnly={activeOnly}
                  scoped={effectiveScope === 'butler'}
                  onToggleScope={toggleScope}
                  foldSignal={foldSignal}
                  onOpenChange={onGroupOpenChange}
                />
              ) : null}
              {live.map((x: SideProject) => (showProjectInTree(x) ? (
                <ProjectGroup
                  key={x.p.key}
                  x={x}
                  leadUnread={data.room_unread?.[`lead:${x.p.key}`] ?? 0}
                  stoppedKeys={stoppedKeys}
                  retiredStoppedKeys={retiredStoppedKeys}
                  qKeys={qKeys}
                  topicSort={topicSort}
                  onProject={activeProjectKey === x.p.key}
                  activeTopicKey={activeTopicProjectKey === x.p.key ? activeTopicKey : ''}
                  retainedKeys={retainedGroups.byProject.get(x.p.key)}
                  topicOrder={sideOrder.topics[x.p.key]}
                  draggableProject={effectiveScope === 'all'}
                  dragEnabled={dragEnabled}
                  canNew={canProjectNew}
                  activeOnly={activeOnly}
                  scoped={effectiveScope === x.p.key}
                  onToggleScope={toggleScope}
                  foldSignal={foldSignal}
                  onOpenChange={onGroupOpenChange}
                />
              ) : null))}
              {scopedOldProject ? (
                <ProjectGroup
                  key={scopedOldProject.p.key}
                  x={scopedOldProject}
                  leadUnread={data.room_unread?.[`lead:${scopedOldProject.p.key}`] ?? 0}
                  stoppedKeys={stoppedKeys}
                  retiredStoppedKeys={retiredStoppedKeys}
                  qKeys={qKeys}
                  topicSort={topicSort}
                  onProject={activeProjectKey === scopedOldProject.p.key}
                  activeTopicKey={activeTopicProjectKey === scopedOldProject.p.key ? activeTopicKey : ''}
                  retainedKeys={retainedGroups.byProject.get(scopedOldProject.p.key)}
                  topicOrder={sideOrder.topics[scopedOldProject.p.key]}
                  dragEnabled={dragEnabled}
                  canNew={canProjectNew}
                  activeOnly={activeOnly}
                  scoped
                  onToggleScope={toggleScope}
                  foldSignal={foldSignal}
                  onOpenChange={onGroupOpenChange}
                />
              ) : null}
              {showOldSection ? (
                <section className={`a-archive a-proj-archive${oldOpen ? ' open' : ''}`} aria-label="历史专项" data-testid="side-history-projects">
                  <button
                    type="button"
                    className="a-archive-toggle"
                    aria-expanded={oldOpen}
                    aria-controls="side-earlier-projects"
                    data-testid="side-history-projects-toggle"
                    onClick={toggleOld}
                  >
                    <span>历史专项</span>
                    <span className="a-archive-count">{historyProjects.length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {oldOpen ? (
                    <VirtualRows
                      id="side-earlier-projects"
                      className="a-archive-list"
                      items={historyProjects}
                      scroller={scroller}
                      min={SIDE_HISTORY_VIRTUAL_MIN}
                      overscan={6}
                      gap={4}
                      estimate={() => 34}
                      keyOf={(x: SideProject) => x.p.key}
                      row={(x: SideProject, _i: number, p: RowProps | null) => (
                        <ProjectGroup
                          rowRef={p?.ref}
                          dataIndex={p?.['data-index']}
                          allowVirtualTopics={false}
                          x={x}
                          leadUnread={data.room_unread?.[`lead:${x.p.key}`] ?? 0}
                          stoppedKeys={stoppedKeys}
                          retiredStoppedKeys={retiredStoppedKeys}
                          qKeys={qKeys}
                          topicSort={topicSort}
                          onProject={activeProjectKey === x.p.key}
                          activeTopicKey={activeTopicProjectKey === x.p.key ? activeTopicKey : ''}
                          retainedKeys={retainedGroups.byProject.get(x.p.key)}
                          topicOrder={sideOrder.topics[x.p.key]}
                          dragEnabled={dragEnabled}
                          canNew={canProjectNew}
                          activeOnly={false}
                          scoped={effectiveScope === x.p.key}
                          onToggleScope={toggleScope}
                          foldSignal={foldSignal}
                          onOpenChange={onGroupOpenChange}
                        />
                      )}
                    />
                  ) : null}
                </section>
              ) : null}
              {!data.butler_key && effectiveScope === 'all' && (!activeOnly || visibleLooseNoButler.length > 0) ? (
                <>
                  <div
                    className={`sec a-sech${showLooseDrop && zoneDrop.overKind === 'loosezone' ? ' drag-over' : ''}`}
                    id="side-topics"
                    title={groups.length || chats.length ? '不属于专项、不在群里的话题' : undefined}
                    onDragOver={showLooseDrop ? (e: React.DragEvent) => {
                      e.preventDefault();
                      e.dataTransfer.dropEffect = 'move';
                      dragActions.hover({ kind: 'loosezone', key: 'loose' });
                    } : undefined}
                    onDrop={showLooseDrop ? (e: React.DragEvent) => {
                      e.preventDefault();
                      e.stopPropagation();
                      dragActions.dropOnLooseZone();
                    } : undefined}
                  >
                    <span>普通话题（最近） <b className="a-secn">{visibleLooseNoButler.length}</b></span>
                    {showLooseDrop ? (
                      <span
                        className={`a-loose-pill${zoneDrop.overKind === 'loosezone' ? ' drag-over' : ''}`}
                        data-testid="side-loose-dropzone"
                      >
                        拖到这里移出专项
                      </span>
                    ) : null}
                  </div>
                  <TopicZoneCtx.Provider value={looseZone}>
                    {shownN >= SIDE_TOPIC_VIRTUAL_MIN && visibleLooseNoButler.length >= SIDE_TOPIC_VIRTUAL_MIN ? (
                      <VirtualRows
                        items={visibleLooseNoButler.slice(0, shownN)}
                        scroller={scroller}
                        min={SIDE_TOPIC_VIRTUAL_MIN}
                        overscan={8}
                        gap={1}
                        estimate={() => 32}
                        keyOf={(t: SnapshotTopic) => t.key}
                        row={(t: SnapshotTopic, _i: number, p: RowProps | null) => (
                          <TopicRow rowRef={p?.ref} dataIndex={p?.['data-index']} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} retiredStopped={retiredStoppedKeys.has(t.key)} pin={canPin} calm={!looseHotKeys.has(t.key)} />
                        )}
                      />
                    ) : (
                      visibleLooseNoButler.slice(0, shownN).map((t: SnapshotTopic) => (
                        <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} retiredStopped={retiredStoppedKeys.has(t.key)} pin={canPin} calm={!looseHotKeys.has(t.key)} />
                      ))
                    )}
                  </TopicZoneCtx.Provider>
                  {visibleLooseNoButler.length > shownN ? (
                    <LoadMore root={scroller} at={shownN} left={visibleLooseNoButler.length - shownN} onMore={() => setShown(shownN + LOOSE_PAGE)} />
                  ) : null}
                </>
              ) : null}
              {allowChats && chats.some(showChatInTree) ? (
                <section className={`a-archive a-groups-archive${groupsOpen ? ' open' : ''}`} id="side-groups" aria-label="群聊">
                  <button
                    type="button"
                    className="a-archive-toggle"
                    aria-expanded={groupsOpen}
                    aria-controls="side-groups-list"
                    title="群里 @ 机器人开的话题，一个群一行"
                    onClick={toggleGroups}
                  >
                    <span>群聊</span>
                    <span className="a-archive-count">{chats.filter(showChatInTree).length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {groupsOpen ? (
                    <div className="a-archive-list" id="side-groups-list">
                      {chats.map((g: SideGroup) => (showChatInTree(g) ? (
                        <ChatGroup key={g.key} g={g} stoppedKeys={stoppedKeys} retiredStoppedKeys={retiredStoppedKeys} qKeys={qKeys} topicSort={topicSort} onGroup={activeGroupKey === g.key} activeTopicKey={activeTopicChatKey === g.key ? activeTopicKey : ''} retainedKeys={retainedGroups.byChat.get(g.key)} activeOnly={activeOnly} foldSignal={foldSignal} onOpenChange={onGroupOpenChange} />
                      ) : null))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {!activeOnly && (effectiveScope === 'all' || effectiveScope === 'butler') && unnumbered.length ? (
                <>
                  <div className={`a-grp a-old${unOpen ? ' open' : ''}`}>
                    <div className="a-grph">
                      <button type="button" className="a-chev" aria-expanded={unOpen} aria-label={unOpen ? '收起未编号的话题' : '展开未编号的话题'} onClick={() => setUnOpen(!unOpen)}>
                        <ChevronRight />
                      </button>
                      <button type="button" className="a-gname" onClick={() => setUnOpen(!unOpen)}>未编号</button>
                      <em className="a-cnt">{unnumbered.length}</em>
                    </div>
                    {unOpen ? (
                      <div className="a-grpb">
                        {unShown >= SIDE_TOPIC_VIRTUAL_MIN && unnumbered.length >= SIDE_TOPIC_VIRTUAL_MIN ? (
                          <VirtualRows
                            items={unnumbered.slice(0, unShown)}
                            scroller={scroller}
                            min={SIDE_TOPIC_VIRTUAL_MIN}
                            overscan={8}
                            gap={1}
                            estimate={() => 32}
                            keyOf={(t: SnapshotTopic) => t.key}
                            row={(t: SnapshotTopic, _i: number, p: RowProps | null) => (
                              <TopicRow rowRef={p?.ref} dataIndex={p?.['data-index']} t={t} active={isOn(t)} pin={canPin} calm />
                            )}
                          />
                        ) : (
                          unnumbered.slice(0, unShown).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} pin={canPin} calm />)
                        )}
                        {unnumbered.length > unShown ? (
                          <LoadMore root={scroller} at={unShown} left={unnumbered.length - unShown} onMore={() => setUnShown(unShown + LOOSE_PAGE)} />
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </>
              ) : null}
              {activeOnlyEmpty ? (
                <div className="s1-tree-empty" data-testid="side-active-empty">
                  <span>当前没有活跃话题</span>
                  <button type="button" className="btn sm" onClick={() => setActiveOnlyStill(false)}>显示全部话题</button>
                </div>
              ) : null}
            </SideDragCtx.Provider>
          )}
        </GlideMenu>
        </SideScrollerCtx.Provider>
        </SideCapsCtx.Provider>
      </div>
      {mini ? null : <SideMenu />}
      <div className="sidefoot">
        <SideSettings mini={mini} href={settingsHref} pending={pending} words={pendingWords(pend)} upMark={upMark} />
        {!mini && upMark ? (
          <Link to="/settings/upgrade" className="short up-new" title="版本与更新">{upMark}</Link>
        ) : null}
        {/* 深色、浅色切换（T842）：常驻在设置旁，哪一页都能点；收起的侧栏里叠在设置上面 */}
        <ThemeToggle />
        {mini ? null : <Avatar />}
      </div>
    </aside>
  );
});

/** 电脑侧栏和拖宽的把手：单独订阅“侧栏收起”，窄桌面（768–1023px）与 1024 分屏自动图标轨，全站统一支持按钮与 Cmd/Ctrl+B 手动折叠展开 */
export const SideArea = React.memo(function SideArea() {
  const userCollapsed: boolean = useCollapsed();
  const wide: boolean = useIsWide();
  const loc = useLocation();
  const split = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const noteRail = useGlobalNoteRailState();
  const inSettings: boolean = isSettingsPath(loc.pathname);
  const [narrowOpen, setNarrowOpen] = useState<boolean>(false);
  const [splitExpandOverride, setSplitExpandOverride] = useState<boolean>(false);
  const collapsed: boolean = userCollapsed || !wide;
  const splitAutoMini: boolean = wide && shouldAutoMiniSideForSplit(split, viewportWidth);
  const noteAutoMini: boolean = useMemo(() => {
    if (!wide || inSettings || !noteRail.open) return false;
    const visCount: number = visiblePanesOf(split, viewportWidth).length;
    return computeGlobalNoteRailLayout({
      viewportWidth,
      visiblePaneCount: visCount,
      split2Dir: rootSplitDirOf(split.root),
      widthPreset: noteRail.widthPreset,
      userSideCollapsed: userCollapsed,
    }).autoCollapseSide;
  }, [wide, inSettings, noteRail.open, noteRail.widthPreset, split, viewportWidth, userCollapsed]);
  const autoMiniWanted: boolean = splitAutoMini || noteAutoMini;
  useEffect(() => {
    if (!autoMiniWanted) setSplitExpandOverride(false);
  }, [autoMiniWanted]);
  useEffect(() => {
    if (wide) setNarrowOpen(false);
  }, [wide]);
  useEffect(() => {
    setNarrowOpen(false);
  }, [loc.pathname]);
  useEffect(() => {
    if (!narrowOpen) return undefined;
    const onEsc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setNarrowOpen(false);
    };
    window.addEventListener('keydown', onEsc);
    return () => window.removeEventListener('keydown', onEsc);
  }, [narrowOpen]);
  const effectiveAutoMini: boolean = autoMiniWanted && !splitExpandOverride;
  const mini: boolean = wide ? (userCollapsed || effectiveAutoMini) : !narrowOpen;
  const onToggle = useCallback((): void => {
    if (!wide) {
      setNarrowOpen((v: boolean) => !v);
      return;
    }
    if (mini) {
      if (effectiveAutoMini) setSplitExpandOverride(true);
      if (userCollapsed) setCollapsed(false);
    } else if (autoMiniWanted && splitExpandOverride && !userCollapsed) {
      setSplitExpandOverride(false);
    } else {
      setCollapsed(true);
    }
  }, [wide, mini, userCollapsed, autoMiniWanted, effectiveAutoMini, splitExpandOverride]);
  const onToggleRef = useRef<() => void>(onToggle);
  onToggleRef.current = onToggle;
  useEffect(() => {
    if (inSettings) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.defaultPrevented || e.altKey || e.shiftKey) return;
      const modOk: boolean = isMacPlatform()
        ? (e.metaKey && !e.ctrlKey)
        : (e.ctrlKey && !e.metaKey);
      if (!modOk) return;
      if (e.code !== 'KeyB' && e.key.toLowerCase() !== 'b') return;
      if (isShortcutBlockedByIme(e)) return;
      if (isInModalOverlay(e.target, document) || isInModalOverlay(document.activeElement, document)) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      e.preventDefault();
      onToggleRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [inSettings]);
  return (
    <>
      {!wide && narrowOpen ? <div className="side-narrow-scrim" aria-hidden="true" onClick={() => setNarrowOpen(false)} /> : null}
      <Sidebar
        mini={mini}
        narrowOpen={!wide && narrowOpen}
        splitMini={mini && effectiveAutoMini}
        noteAutoMini={mini && noteAutoMini && !splitExpandOverride}
        onToggle={onToggle}
      />
      {collapsed || effectiveAutoMini ? null : <PaneHandle spec={SIDE_PANE} />}
    </>
  );
});
