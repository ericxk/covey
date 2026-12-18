import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import {
  Activity,
  Archive,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Gauge,
  Hash,
  LayoutGrid,
  Link2,
  ListFilter,
  MessageSquarePlus,
  MoreHorizontal,
  Pin,
  Plus,
  Search,
  Settings,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { QuestionView, SettingsDeviceRow, SettingsNodesPage, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useCatalogSummary, useSettings, useSnapshot, useSnapshotLive, useStats, useTidy, useWebOps } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { putRoomRead } from '@client/src/api/workbench';
import { pinsShown } from '@client/src/data/topicPins';
import { computeAllTopicsTotal } from '@client/src/data/catalogData';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { activityHref, copyActionLink, openPhoneAction, useActionCaps } from './actions';
import { AutonomyCapsule } from './AutonomyCapsule';
import { useStoppedBg, visibleBg } from './BgCommandBits';
import { ActCard, HaltCard, ResultRow, RunRow } from './Board';
import { formatCount } from './boardLedger';
import { BoardRail } from './BoardRail';
import { staleWords } from './format';
import { canDo } from './webOps';
import { openFeedbackDialog } from './feedbackDialogState';
import { useCancelled } from './LaterBits';
import { revisitMark } from './laterWords';
import { STATES } from './look.gen';
import { Sheet } from './m/Sheet';
import {
  buildMobileLobby,
  LOBBY_FILTERS,
  sameLobbyRow,
  type LobbyFilter,
  type LobbyPinnedItem,
} from './mobileLobby';
import {
  formatTopicRowTimeText,
  MOBILE_INLINE_EXPAND_MAX,
  MobileButlerTreeCard,
  MobileGroupChatList,
  MobileProjectTreeCard,
  MobileTopicTreeRow,
  useTouchLongPress,
} from './MobileTreeGroup';
import { MobileOfflineSlot } from './OfflineBar';
import { OwnerSendBoardPanel } from './OwnerSendCard';
import { pluginsSupported } from './plugins';
import { isHalted, projectResultTopic } from './projectData';
import { machineRows } from './railData';
import { TopicBadge } from './RoleAvatar';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { GROUP_EXPAND_STEP, useStoppedSeenMap } from './sideGroupTopics';
import { applySavedOrder, useSideOrder } from './sidePrefs';
import { applySideStoppedRetire, sideView, type SideProject } from './sideTree';
import { TidyPanel } from './Tidy';
import { failedRun, look as tidyLook } from './tidyData';
import {
  isLeadTopic,
  openQuestionKeys,
  openQuestionMap,
  partitionResultTopics,
  selectTopicDelivery,
  selectTopicView,
  type SelectedDeliveryView,
} from './topicSelectors';
import { Dot, useTick } from './ui';
import * as U from './unread';
import {
  SIDEBAR_APPS_CAP,
  collectWorkbenchApps,
  orderWorkbenchApps,
  partitionWorkbenchApps,
  resolveAppBadge,
  useWorkbenchAppsPrefs,
  type WorkbenchAppItem,
} from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import './m/lobby-history.css';

const LOBBY_ROW_GAP = 8;
const LAYER_HD_HEIGHT = 30;
const LAYER_HD_ERROR_HEIGHT = 40;
const RESULT_ROW_HEIGHT = 76;
const RUN_ROW_HEIGHT = 76;
const HOME_ACT_PREVIEW_CAP = 2;
const HOME_RESULT_PREVIEW_CAP = 3;
const HOME_PROJECTS_CAP = 6;
const HOME_HIST_PREVIEW_CAP = 5;
const HOME_UNNUMBERED_CAP = 5;

interface HomeLayerSection {
  key: 'live' | 'shipping' | 'other';
  label: string;
  hint: string;
  tone: 'live' | 'shipping' | 'other';
  count: number;
  heldCount: number;
}

type HomeListEntry =
  | { kind: 'result'; key: string; topic: SnapshotTopic; delivery: SelectedDeliveryView }
  | { kind: 'run'; key: string; topic: SnapshotTopic; project?: SnapshotProject }
  | { kind: 'layer-hd'; key: string; section: HomeLayerSection };

const homeEntryKey = (entry: HomeListEntry): string => entry.key;

type HomeActPreviewItem =
  | { kind: 'topic'; key: string; topic: SnapshotTopic; tone: 'waiting' | 'stopped' | 'stuck'; q?: QuestionView }
  | { kind: 'halted'; key: string; project: SnapshotProject };

// 置顶行包 memo（sameLobbyRow）：保活池露出或快照刷新时未变化的行不重画
const PinnedRow = React.memo(function PinnedRow({ item }: { item: LobbyPinnedItem }) {
  const press = useTouchLongPress(() => openPhoneAction({ kind: 'topic', topic: item.topic }));
  const replaceWord: boolean = Boolean(item.deliveryPhase) && (item.tone === 'result' || item.tone === 'done');
  const showDot: boolean = item.tone !== 'done' && item.tone !== 'idle' && item.tone !== 'cancelled';
  return (
    <Link
      to={item.to}
      className="m-pin-row"
      data-testid={`pin-row-${item.number ? `T${item.number}` : item.key}`}
      {...press}
    >
      <span className="m-tree-tdot" aria-hidden="true">
        {showDot ? <Dot tone={item.tone} /> : null}
      </span>
      {item.number ? <TopicBadge number={item.number} /> : null}
      <span className="m-pin-title">{item.title}</span>
      {item.deliveryPhase ? (
        <span
          className={`m-del-tag short tone-${item.deliveryPhaseTone ?? 'neutral'}${item.deliveryHeld ? ' is-held' : ''}${item.deliveryMeasured === false ? ' is-unmeasured' : ''}`}
          title={item.deliveryTip || undefined}
          aria-label={item.deliveryTip || item.deliveryPhase}
          data-testid="lobby-delivery-tag"
          data-held={item.deliveryHeld ? '1' : undefined}
          data-measured={item.deliveryMeasured === false ? '0' : undefined}
        >
          {item.deliveryPhase}
        </span>
      ) : null}
      {item.word && !replaceWord ? <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span> : null}
    </Link>
  );
}, sameLobbyRow);

/** 手机首页页头同步提醒：正常在线时保持干净，仅同步中或停推超时才显轻量文案 */
const HomeMobileSyncLive: React.FC<{ live: boolean }> = ({ live }) => {
  const syncedAtIso: string | null = useSyncedAt();
  const now: number = useTick(30000);
  const stale: string = live ? staleWords(syncedAtIso, now * 1000) : '';
  const text: string = !live ? '正在同步…' : stale;
  if (!text) return null;
  return <span className={`m-hdr-sub${stale ? ' is-stale' : ''}`}>{text}</span>;
};

const HomeMobileSync: React.FC<{ live: boolean }> = ({ live }) => {
  const paneActive: boolean = usePaneActive();
  return paneActive ? <HomeMobileSyncLive live={live} /> : null;
};

/** 仅当服务端支持 feedback_submit 时渲染的底部轻入口（不挤占顶栏和底栏） */
const HomeFeedbackArchiveRow: React.FC = () => {
  const ops = useWebOps();
  if (!canDo(ops, 'feedback_submit')) return null;
  return (
    <button
      type="button"
      className="m-arch-row"
      data-testid="home-feedback-btn"
      onClick={() => openFeedbackDialog()}
    >
      <MessageSquarePlus className="m-arch-ico" aria-hidden="true" />
      <span className="m-arch-lbl">反馈问题</span>
      <ChevronRight className="m-arch-chev" aria-hidden="true" />
    </button>
  );
};

/** 仅当已装插件提供工作台应用时渲染的底部轻分组（保留低频 ambient 索引订阅） */
const HomeAppsArchiveRow: React.FC = () => {
  const ops = useSettings().data?.data?.ops;
  const supported: boolean = pluginsSupported(ops);
  const idx = usePluginsIndex(supported, 'ambient');
  const prefs = useWorkbenchAppsPrefs();
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);

  const ordered: WorkbenchAppItem[] = useMemo(() => {
    if (!supported) return [];
    return orderWorkbenchApps(collectWorkbenchApps(idx.data?.data), prefs.order);
  }, [supported, idx.data?.data, prefs.order]);

  const part = useMemo(
    () => partitionWorkbenchApps(ordered, '', false, SIDEBAR_APPS_CAP),
    [ordered],
  );

  if (ordered.length === 0) return null;

  const renderBadge = (app: WorkbenchAppItem): React.ReactNode => {
    const resolved = resolveAppBadge(app);
    if (resolved) {
      if (resolved.kind === 'count') {
        return <span className={`m-app-badge tone-${resolved.tone}`}>{resolved.text}</span>;
      }
      return <span className={`side-app-dot tone-${resolved.tone}`} aria-hidden="true" />;
    }
    if (app.attention) {
      return <span className="side-app-dot tone-wait" aria-hidden="true" />;
    }
    return null;
  };

  return (
    <>
      <button
        type="button"
        className="m-arch-row"
        aria-haspopup="dialog"
        aria-expanded={sheetOpen}
        data-testid="mobile-apps-all-btn"
        onClick={() => setSheetOpen(true)}
      >
        <LayoutGrid className="m-arch-ico" aria-hidden="true" />
        <span className="m-arch-lbl">已装应用</span>
        <span className="m-arch-val short">{ordered.length} 个</span>
        {part.bubbledBadge ? (
          <span
            className={`side-apps-bubble tone-${part.bubbledBadge.tone}`}
            title={part.bubbledBadge.summary}
            aria-label={part.bubbledBadge.summary}
          />
        ) : null}
        <ChevronRight className="m-arch-chev" aria-hidden="true" />
      </button>

      <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title={`已装应用（${ordered.length}）`} className="m-apps-sheet">
        <div data-testid="mobile-apps-sheet">
          <div className="m-apps-sheet-hd">
            <Link
              to="/settings/plugins"
              className="m-apps-sheet-manage"
              onClick={() => setSheetOpen(false)}
            >
              管理插件
            </Link>
          </div>
          <div className="m-apps-grid">
            {ordered.map((app: WorkbenchAppItem) => {
              const b = renderBadge(app);
              if (app.template === 'external_link' && app.externalUrl) {
                return (
                  <a
                    key={app.key}
                    href={app.externalUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="m-app-tile"
                    onClick={() => setSheetOpen(false)}
                  >
                    <span className="m-app-tile-ico">
                      <WorkbenchIcon name={app.icon} />
                    </span>
                    <span className="m-app-tile-lbl">{app.shortTitle}</span>
                    {b ? <span className="m-app-tile-b">{b}</span> : null}
                    <ExternalLink aria-hidden="true" />
                  </a>
                );
              }
              return (
                <Link
                  key={app.key}
                  to={app.route}
                  className="m-app-tile"
                  onClick={() => setSheetOpen(false)}
                >
                  <span className="m-app-tile-ico">
                    <WorkbenchIcon name={app.icon} />
                  </span>
                  <span className="m-app-tile-lbl">{app.shortTitle}</span>
                  {b ? <span className="m-app-tile-b">{b}</span> : null}
                </Link>
              );
            })}
          </div>
        </div>
      </Sheet>
    </>
  );
};

/** 仅在点开顶栏「运行状态」图标时挂载，内置自主托管开关与 BoardRail 完整详情，首页零外露 */
const HomeRailSheetBody: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const { data: st } = useStats();
  return (
    <div className="m-rail-sheet-body" data-testid="home-rail-sheet-body">
      <div className="m-rail-autonomy">
        <span className="m-rail-autonomy-lbl">自动托管</span>
        <AutonomyCapsule compact />
      </div>
      <BoardRail st={st} topics={topics} />
    </div>
  );
};

/** 手机一级「首页」（对齐电脑端层级）：
 *  干净顶栏（运行状态按需收进图标抽屉）+ 4 状态筛选 + 待处理/有结果精简预览 + 置顶（默认展开）+
 *  活跃专项树（点专项直进负责人对话，默认露 3 条子话题）+ 管家与独立话题树 + 折叠归档（群聊/历史专项/未编号/全部动态/全部话题）。 */
const MobileLobbyPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const { data: settings } = useSettings();
  const catalog = useCatalogSummary(Boolean(snap));
  const caps = useActionCaps();
  const pend = usePending();
  const upMark: string = useUpgradeMark();
  const goneBg = useStoppedBg();
  const cancelledRev = useCancelled();
  const stoppedSeen = useStoppedSeenMap();
  const sideOrder = useSideOrder();
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();

  const [pinsExpanded, setPinsExpanded] = useState<boolean>(false);
  const [projOpenOverrides, setProjOpenOverrides] = useState<Record<string, boolean>>({});
  const [projExtra, setProjExtra] = useState<Record<string, number>>({});
  const [butlerOpen, setButlerOpen] = useState<boolean>(true);
  const [butlerExtra, setButlerExtra] = useState<number>(0);
  const [groupsOpen, setGroupsOpen] = useState<boolean>(false);
  const [histOpen, setHistOpen] = useState<boolean>(false);
  const [histOpenMap, setHistOpenMap] = useState<Record<string, boolean>>({});
  const [unnumberedOpen, setUnnumberedOpen] = useState<boolean>(false);
  const [unnumberedCap, setUnnumberedCap] = useState<number>(HOME_UNNUMBERED_CAP);
  const [activitySheetOpen, setActivitySheetOpen] = useState<boolean>(false);
  const [railOpen, setRailOpen] = useState<boolean>(false);
  const scrollRef = React.useRef<HTMLDivElement | null>(null);

  const rawFilter: string = params.get('f') ?? 'all';
  const filter: LobbyFilter = LOBBY_FILTERS.some((f) => f.key === rawFilter) ? (rawFilter as LobbyFilter) : 'all';
  const setFilter = useCallback((next: LobbyFilter): void => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    const sp = new URLSearchParams(params);
    if (next === 'all') sp.delete('f');
    else sp.set('f', next);
    setParams(sp, { replace: true });
  }, [params, setParams]);

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [filter]);

  const view = useMemo(
    () => (snap ? buildMobileLobby(snap, now, live, filter, undefined, tidy) : null),
    [snap, now, live, filter, tidy],
  );
  const baseTree = useMemo(
    () => (snap ? sideView(snap, now, tidy, live) : null),
    [snap, now, tidy, live],
  );
  const tree = useMemo(
    () => (baseTree ? applySideStoppedRetire(baseTree, now, live, stoppedSeen) : null),
    [baseTree, now, live, stoppedSeen],
  );

  const openActivitySheet = useCallback((): void => setActivitySheetOpen(true), []);
  const openRailSheet = useCallback((): void => setRailOpen(true), []);
  const activityPress = useTouchLongPress(openActivitySheet);

  const allTopics: SnapshotTopic[] = useMemo(
    () => (snap ? snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic') : []),
    [snap],
  );
  const qKeys: Set<string> = useMemo(() => (snap ? openQuestionKeys(snap) : new Set<string>()), [snap]);
  const qBy: Map<string, QuestionView> = useMemo(() => (snap ? openQuestionMap(snap) : new Map<string, QuestionView>()), [snap]);
  const projectMap = useMemo(
    () => new Map<string, SnapshotProject>((snap?.projects ?? []).map((p: SnapshotProject) => [p.key, p])),
    [snap?.projects],
  );
  const logoChars: number = tree?.logoChars ?? 4;

  // 顶栏运行状态小圆点：仅读已缓存快照与设置，机器异常亮红点，活跃后台/回看亮微蓝点
  const railDotTone: 'err' | 'brand' | null = useMemo(() => {
    const rawNodes = settings?.data?.nodes;
    const nodesPage = rawNodes && !('error' in rawNodes) ? (rawNodes as SettingsNodesPage) : null;
    const mRows = machineRows(nodesPage?.rows as SettingsDeviceRow[] | undefined);
    if (mRows.some((r) => r.dot === 'down' || r.dot === 'tight')) return 'err';
    const hasBg: boolean = allTopics.some((t: SnapshotTopic) => visibleBg(t, goneBg).length > 0);
    const hasRevisit: boolean = allTopics.some((t: SnapshotTopic) => Boolean(t.revisit) && !cancelledRev.has(revisitMark(t.key, t.revisit!.set_at)));
    return hasBg || hasRevisit ? 'brand' : null;
  }, [settings?.data?.nodes, allTopics, goneBg, cancelledRev]);

  const resultBuckets = useMemo(() => {
    if (!snap || !view) return null;
    const entries = view.counts.unread.map((t: SnapshotTopic) => {
      const project: SnapshotProject | undefined = isLeadTopic(t) && t.project_key
        ? projectMap.get(t.project_key)
        : undefined;
      const done: SnapshotTopic | undefined = project ? projectResultTopic(snap, project) : undefined;
      return { topic: t, delivery: selectTopicDelivery(t, { fallbackTopic: done, tone: 'result' }) };
    });
    return partitionResultTopics(entries, (e) => e.delivery);
  }, [snap, view, projectMap]);

  const orderedResultEntries = useMemo(() => {
    if (!resultBuckets) return [];
    return resultBuckets.hasAnyDeliveryState
      ? [...resultBuckets.live, ...resultBuckets.shipping, ...resultBuckets.other]
      : resultBuckets.other;
  }, [resultBuckets]);

  // 筛选视图（在做 / 有结果）共用单 VirtualRows
  const allEntries: HomeListEntry[] = useMemo(() => {
    if (!view) return [];
    if (filter === 'running') {
      return view.counts.running.map((topic: SnapshotTopic): HomeListEntry => ({
        kind: 'run',
        key: `run:${topic.key}`,
        topic,
        project: topic.project_key ? projectMap.get(topic.project_key) : undefined,
      }));
    }
    if (filter === 'result' && resultBuckets) {
      if (!resultBuckets.hasAnyDeliveryState) {
        return resultBuckets.other.map(({ topic, delivery }): HomeListEntry => ({
          kind: 'result',
          key: `res:${topic.key}`,
          topic,
          delivery,
        }));
      }
      const list: HomeListEntry[] = [];
      if (resultBuckets.live.length > 0) {
        list.push({
          kind: 'layer-hd',
          key: 'hd:live',
          section: { key: 'live', label: '已生效可用', hint: '可直接查看或验收', tone: 'live', count: resultBuckets.live.length, heldCount: 0 },
        });
        for (const { topic, delivery } of resultBuckets.live) {
          list.push({ kind: 'result', key: `res:${topic.key}`, topic, delivery });
        }
      }
      if (resultBuckets.shipping.length > 0) {
        list.push({
          kind: 'layer-hd',
          key: 'hd:shipping',
          section: {
            key: 'shipping',
            label: '排队上线中',
            hint: '在合入、测试或发布路上',
            tone: 'shipping',
            count: resultBuckets.shipping.length,
            heldCount: resultBuckets.heldCount,
          },
        });
        for (const { topic, delivery } of resultBuckets.shipping) {
          list.push({ kind: 'result', key: `res:${topic.key}`, topic, delivery });
        }
      }
      if (resultBuckets.other.length > 0) {
        list.push({
          kind: 'layer-hd',
          key: 'hd:other',
          section: { key: 'other', label: '其余结果', hint: '未附交付阶段', tone: 'other', count: resultBuckets.other.length, heldCount: 0 },
        });
        for (const { topic, delivery } of resultBuckets.other) {
          list.push({ kind: 'result', key: `res:${topic.key}`, topic, delivery });
        }
      }
      return list;
    }
    return [];
  }, [view, filter, projectMap, resultBuckets]);

  const estimateAllEntry = useCallback((entry: HomeListEntry): number => {
    if (entry.kind === 'layer-hd') return entry.section.heldCount > 0 ? LAYER_HD_ERROR_HEIGHT : LAYER_HD_HEIGHT;
    if (entry.kind === 'result') return RESULT_ROW_HEIGHT;
    return RUN_ROW_HEIGHT;
  }, []);

  const renderAllEntry = useCallback(
    (entry: HomeListEntry, _i: number, p: RowProps | null): React.ReactNode => {
      if (entry.kind === 'layer-hd') {
        const sec = entry.section;
        return (
          <div
            ref={p?.ref}
            data-index={p?.['data-index']}
            className={`m-layer-hd m-layer-hd-entry tone-${sec.tone}`}
            data-testid={`lobby-sec-${sec.key}`}
          >
            <span className="m-layer-dot" aria-hidden="true" />
            <span className="m-layer-lbl">{sec.label}</span>
            <span className="m-layer-cnt short">{sec.count}</span>
            {sec.heldCount > 0 ? (
              <span className="m-del-tag short tone-err is-held" data-testid="lobby-held-cnt">
                {sec.heldCount} 项停住
              </span>
            ) : (
              <span className="m-layer-hint">{sec.hint}</span>
            )}
          </div>
        );
      }
      if (entry.kind === 'result' && snap) {
        return (
          <div ref={p?.ref} data-index={p?.['data-index']} className="m-home-card-slot">
            <ResultRow t={entry.topic} snap={snap} delivery={entry.delivery} />
          </div>
        );
      }
      if (entry.kind === 'run') {
        return (
          <div ref={p?.ref} data-index={p?.['data-index']} className="m-home-card-slot">
            <RunRow t={entry.topic} p={entry.project} qKeys={qKeys} />
          </div>
        );
      }
      return null;
    },
    [snap, qKeys],
  );

  const orderedLiveProjects: SideProject[] = useMemo(
    () => (tree ? applySavedOrder(tree.live, (g: SideProject) => g.p.key, sideOrder.projects, { newFirst: true }) : []),
    [tree, sideOrder.projects],
  );

  const orderedPinned: LobbyPinnedItem[] = useMemo(
    () => (view ? applySavedOrder(view.pinned, (item: LobbyPinnedItem) => item.key, sideOrder.pins, { newFirst: false }) : []),
    [view, sideOrder.pins],
  );

  const collapseProjectMore = useCallback((key: string): void => {
    setProjExtra((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }, []);

  const toggleProjectOpen = useCallback((key: string, defaultOpen: boolean): void => {
    setProjOpenOverrides((prev) => {
      const nextOpen: boolean = !(key in prev ? prev[key] : defaultOpen);
      if (!nextOpen) collapseProjectMore(key);
      return { ...prev, [key]: nextOpen };
    });
  }, [collapseProjectMore]);

  const toggleHistCardOpen = useCallback((key: string): void => {
    setHistOpenMap((prev) => {
      const nextOpen: boolean = !prev[key];
      if (!nextOpen) collapseProjectMore(key);
      return { ...prev, [key]: nextOpen };
    });
  }, [collapseProjectMore]);

  const expandProjectMore = useCallback((key: string): void => {
    setProjExtra((prev) => ({
      ...prev,
      [key]: Math.min(MOBILE_INLINE_EXPAND_MAX, (prev[key] ?? 0) + GROUP_EXPAND_STEP),
    }));
  }, []);

  const toggleButlerOpen = useCallback((): void => {
    setButlerOpen((prev: boolean) => {
      const nextOpen: boolean = !prev;
      if (!nextOpen) setButlerExtra(0);
      return nextOpen;
    });
  }, []);

  // 桌面访问 /lobby 直接回到主工作台看板
  if (desktop) return <Navigate to="/" replace />;
  if (!snap || !view || !tree) return null;

  const { counts, filterCounts, activityItem } = view;
  const showNew: boolean = settings?.data ? caps.canLaunch : true;
  const canProjectNew: boolean = showNew && Boolean(settings?.data?.launch?.supports_project);
  const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
  const settingsAria: string = hasSettingsDot
    ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
    : '设置';

  const filterCount = (k: LobbyFilter): number => {
    if (k === 'waiting') return filterCounts.waiting;
    if (k === 'running') return filterCounts.running;
    if (k === 'result') return filterCounts.result;
    return 0;
  };

  const hasOwnerSendDrafts: boolean = allTopics.some((t: SnapshotTopic) => Boolean(t.owner_send?.length));
  const allActCards: HomeActPreviewItem[] = [
    ...counts.waiting.map((topic: SnapshotTopic): HomeActPreviewItem => ({
      kind: 'topic',
      key: `w:${topic.key}`,
      topic,
      tone: 'waiting',
      q: qBy.get(topic.key),
    })),
    ...counts.stopped.map((topic: SnapshotTopic): HomeActPreviewItem => ({
      kind: 'topic',
      key: `s:${topic.key}`,
      topic,
      tone: 'stopped',
    })),
    ...counts.halted.map((project: SnapshotProject): HomeActPreviewItem => ({
      kind: 'halted',
      key: `h:${project.key}`,
      project,
    })),
    ...counts.stuck.map((topic: SnapshotTopic): HomeActPreviewItem => ({
      kind: 'topic',
      key: `k:${topic.key}`,
      topic,
      tone: 'stuck',
    })),
  ];
  const actPreview: HomeActPreviewItem[] = allActCards.slice(0, HOME_ACT_PREVIEW_CAP);
  const extraActCount: number = Math.max(0, allActCards.length - actPreview.length);
  const resultPreview = orderedResultEntries.slice(0, HOME_RESULT_PREVIEW_CAP);

  const allTopicsTotal: number = computeAllTopicsTotal({
    catalogReady: catalog.ready,
    olderTotal: catalog.olderTotal,
    catalogTotal: catalog.allTotal,
    catalogComplete: catalog.complete,
    catalogRows: catalog.rows,
    snapTopicKeys: allTopics.map((t: SnapshotTopic) => t.key),
    ledger: null,
  });

  const tidyView = tidy ? tidyLook(tidy) : null;
  const tidyActive: boolean = Boolean(
    tidyView && (tidyView.running || Boolean(failedRun(tidyView)) || tidyView.open.length > 0 || tidyView.settled.length > 0),
  );

  // 置顶（常用）默认展开，规则与电脑侧栏 pinsShown 一致（默认前 5 条，不折叠孤立 1 条）
  const pinCount: number = pinsShown(orderedPinned.length, pinsExpanded);
  const shownPins: LobbyPinnedItem[] = orderedPinned.slice(0, pinCount);
  const hiddenPinsCount: number = Math.max(0, orderedPinned.length - pinCount);

  // 活跃专项默认最多展前 6 个（不折叠孤立 1 个），超出时由区头单一入口「全部 N 个专项 ›」进专项页，避免首页重复双入口
  const projectTruncated: boolean = orderedLiveProjects.length > HOME_PROJECTS_CAP + 1;
  const shownLiveProjects: SideProject[] = projectTruncated
    ? orderedLiveProjects.slice(0, HOME_PROJECTS_CAP)
    : orderedLiveProjects;

  const isTrulyEmpty: boolean = filter === 'all'
    && counts.actTotal === 0
    && !hasOwnerSendDrafts
    && !tidyActive
    && counts.unreadResults === 0
    && orderedPinned.length === 0
    && orderedLiveProjects.length === 0
    && tree.old.length === 0
    && tree.looseMain.length === 0
    && tree.chats.length === 0
    && tree.looseUnnumbered.length === 0;

  return (
    <div
      className="m-lobby-page m-home-page"
      style={{ '--tw': logoChars } as React.CSSProperties}
      data-screen="mobile-home"
      data-testid="mobile-lobby"
    >
      <header className="m-hdr">
        <div className="m-hdr-left">
          <h1 className="m-hdr-title">首页</h1>
          <HomeMobileSync live={live} />
        </div>
        <div className="m-hdr-right">
          <button
            type="button"
            className="m-ico-btn"
            aria-label={railDotTone === 'err' ? '运行状态（有机器告警）' : '运行状态与托管'}
            aria-haspopup="dialog"
            data-testid="home-rail-btn"
            onClick={openRailSheet}
          >
            <Gauge aria-hidden="true" />
            {railDotTone ? <span className={`m-ico-dot tone-${railDotTone}`} aria-hidden="true" /> : null}
          </button>
          <Link to="/search" className="m-ico-btn" aria-label="搜索" data-testid="mobile-lobby-search">
            <Search aria-hidden="true" />
          </Link>
          {showNew ? (
            <Link to="/new" className="m-ico-btn" aria-label="新建话题" data-testid="mobile-new-topic">
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
          <Link to="/settings" className="m-ico-btn m-settings-btn" aria-label={settingsAria} data-testid="mobile-settings-btn">
            <Settings aria-hidden="true" />
            {hasSettingsDot ? (
              <span className="m-settings-dot" data-testid="mobile-settings-dot" aria-hidden="true">
                {pend.total > 0 ? (pend.total > 99 ? '99+' : pend.total) : ''}
              </span>
            ) : null}
          </Link>
        </div>
      </header>

      <div className="m-filter-row" role="tablist" aria-label="状态筛选">
        {LOBBY_FILTERS.map((f) => {
          const n: number = filterCount(f.key);
          const on: boolean = filter === f.key;
          return (
            <button
              key={f.key}
              type="button"
              role="tab"
              aria-selected={on}
              className={`m-flt${on ? ' is-on' : ''}${f.key === 'waiting' && n > 0 ? ' is-warn' : ''}`}
              data-lobby-filter={f.key}
              onClick={() => setFilter(f.key)}
            >
              <span>{f.label}</span>
              {f.key !== 'all' && n > 0 ? <span className="m-flt-n short">{n}</span> : null}
            </button>
          );
        })}
      </div>

      <MobileOfflineSlot />

      <div ref={scrollRef} className="m-scroll m-scroll-with-tabs" data-testid="mobile-lobby-scroll">
        {filter === 'all' ? (
          isTrulyEmpty ? (
            <div className="m-lobby-empty" data-testid="home-empty-state">
              <b>还没有对话</b>
              <span>发一句要办的事，或先找管家聊一聊。</span>
              <div className="m-empty-acts">
                {showNew ? (
                  <Link to="/new" className="btn pri m-empty-cta" data-testid="home-empty-new">
                    <Plus aria-hidden="true" />
                    <span>新建话题</span>
                  </Link>
                ) : null}
                <Link to="/butler" className="btn m-empty-cta" data-testid="home-empty-butler">
                  和管家说
                </Link>
              </div>
            </div>
          ) : (
            <div className="m-home-stack">
              {counts.actTotal > 0 || hasOwnerSendDrafts ? (
                <section className="m-home-sec" aria-label="要处理" data-testid="home-act-section">
                  <div className="m-home-sech">
                    <span className="m-home-sec-dot tone-waiting" aria-hidden="true" />
                    <h2>要处理</h2>
                    {counts.actTotal > 0 ? <em className="m-home-sec-n short">{counts.actTotal}</em> : null}
                    {extraActCount > 0 ? (
                      <button
                        type="button"
                        className="m-home-sec-all short"
                        data-testid="home-act-more"
                        onClick={() => setFilter('waiting')}
                      >
                        全部
                        <ChevronRight aria-hidden="true" />
                      </button>
                    ) : null}
                  </div>
                  {actPreview.length > 0 ? (
                    <div className="nb-actgrid m-home-cards">
                      {actPreview.map((item: HomeActPreviewItem) => (
                        item.kind === 'halted'
                          ? <HaltCard key={item.key} p={item.project} />
                          : <ActCard key={item.key} t={item.topic} tone={item.tone} q={item.q} snap={snap} />
                      ))}
                    </div>
                  ) : null}
                  <TidyPanel />
                  <OwnerSendBoardPanel topics={allTopics} />
                </section>
              ) : tidyActive ? (
                <section className="m-home-sec" aria-label="整理专项" data-testid="home-tidy-section">
                  <TidyPanel />
                </section>
              ) : null}

              {resultPreview.length > 0 ? (
                <section className="m-home-sec" aria-label="有结果没看" data-testid="home-result-section">
                  <div className="m-home-sech">
                    <span className="m-home-sec-dot tone-result" aria-hidden="true" />
                    <h2>{STATES.result.heading}</h2>
                    <em className="m-home-sec-n short">{counts.unreadResults}</em>
                    {counts.unreadResults > resultPreview.length ? (
                      <button
                        type="button"
                        className="m-home-sec-all short"
                        data-testid="home-result-more"
                        onClick={() => setFilter('result')}
                      >
                        全部
                        <ChevronRight aria-hidden="true" />
                      </button>
                    ) : null}
                  </div>
                  <div className="nb-rows m-home-cards">
                    {resultPreview.map(({ topic, delivery }) => (
                      <ResultRow key={topic.key} t={topic} snap={snap} delivery={delivery} />
                    ))}
                  </div>
                </section>
              ) : null}

              {orderedPinned.length > 0 ? (
                <section className="m-home-sec" aria-label="常用与置顶" data-testid="lobby-pinned">
                  <div className="m-home-sech">
                    <Pin className="m-home-sec-ico" aria-hidden="true" />
                    <h2>置顶</h2>
                    <em className="m-home-sec-n short">{orderedPinned.length}</em>
                  </div>
                  <div className="m-tree-card">
                    <div className="m-pin-list">
                      {shownPins.map((p: LobbyPinnedItem) => (
                        <PinnedRow key={p.key} item={p} />
                      ))}
                    </div>
                    {hiddenPinsCount > 0 || pinsExpanded ? (
                      <button
                        type="button"
                        className="m-tree-more"
                        data-testid="home-pins-toggle"
                        onClick={() => setPinsExpanded((v: boolean) => !v)}
                      >
                        <span>{pinsExpanded ? '收起置顶' : `其余 ${hiddenPinsCount} 个置顶`}</span>
                        {pinsExpanded ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                      </button>
                    ) : null}
                  </div>
                </section>
              ) : null}

              {orderedLiveProjects.length > 0 ? (
                <section className="m-home-sec" aria-label="专项对话" data-testid="home-projects-section">
                  <div className="m-home-sech">
                    <h2>专项</h2>
                    <em className="m-home-sec-n short">{orderedLiveProjects.length}</em>
                    <Link to="/projects" className="m-home-sec-all short" data-testid="home-all-projects-link">
                      {projectTruncated ? `全部 ${orderedLiveProjects.length} 个专项` : '全部专项'}
                      <ChevronRight aria-hidden="true" />
                    </Link>
                  </div>
                  <div className="m-tree-stack">
                    {shownLiveProjects.map((g: SideProject, idx: number) => {
                      const urgent: boolean = g.waiting > 0 || g.stopped > 0 || g.stuck > 0 || g.running > 0 || isHalted(g.p);
                      const defaultOpen: boolean = g.topics.length > 0 && (urgent || idx < 3);
                      const isOpen: boolean = g.p.key in projOpenOverrides ? projOpenOverrides[g.p.key] : defaultOpen;
                      return (
                        <MobileProjectTreeCard
                          key={g.p.key}
                          group={g}
                          qKeys={qKeys}
                          stoppedKeys={tree.alertStoppedKeys}
                          retiredStoppedKeys={tree.retiredStoppedKeys}
                          liveOnline={live}
                          now={now}
                          open={isOpen}
                          onToggleOpen={(k: string) => toggleProjectOpen(k, defaultOpen)}
                          extraShown={projExtra[g.p.key] ?? 0}
                          onExpandMore={expandProjectMore}
                          onCollapseMore={collapseProjectMore}
                          savedTopicOrder={sideOrder.topics[g.p.key]}
                          leadUnread={snap.room_unread?.[`lead:${g.p.key}`] ?? 0}
                          canNew={canProjectNew}
                        />
                      );
                    })}
                  </div>
                </section>
              ) : null}

              {snap.butler_key ? (
                <section className="m-home-sec" aria-label="管家" data-testid="home-butler-section">
                  <div className="m-home-sech">
                    <h2>管家</h2>
                    {tree.looseMain.length > 0 ? <em className="m-home-sec-n short">{tree.looseMain.length}</em> : null}
                  </div>
                  <MobileButlerTreeCard
                    topics={tree.looseMain}
                    qKeys={qKeys}
                    stoppedKeys={tree.alertStoppedKeys}
                    retiredStoppedKeys={tree.retiredStoppedKeys}
                    liveOnline={live}
                    now={now}
                    open={butlerOpen}
                    onToggleOpen={toggleButlerOpen}
                    extraShown={butlerExtra}
                    onExpandMore={() => setButlerExtra((n: number) => Math.min(MOBILE_INLINE_EXPAND_MAX, n + GROUP_EXPAND_STEP))}
                    onCollapseMore={() => setButlerExtra(0)}
                    butlerUnread={snap.room_unread?.butler ?? 0}
                    urgentCount={tree.looseWaiting + tree.looseStopped + tree.looseStuck}
                    runningCount={tree.looseRunning}
                    canNew={showNew}
                  />
                </section>
              ) : null}

              <section className="m-home-sec" aria-label="更多与历史" data-testid="home-archive-section">
                <div className="m-home-sech">
                  <h2>更多</h2>
                </div>
                <div className="m-arch-card">
                  {tree.chats.length > 0 ? (
                    <div className="m-arch-block" data-testid="lobby-groups">
                      <button
                        type="button"
                        className="m-arch-row"
                        aria-expanded={groupsOpen}
                        data-testid="lobby-toggle-groups"
                        onClick={() => setGroupsOpen((v: boolean) => !v)}
                      >
                        <Hash className="m-arch-ico" aria-hidden="true" />
                        <span className="m-arch-lbl">群聊</span>
                        <span className="m-arch-val short">{tree.chats.length} 个</span>
                        {groupsOpen ? <ChevronDown className="m-arch-chev" aria-hidden="true" /> : <ChevronRight className="m-arch-chev" aria-hidden="true" />}
                      </button>
                      {groupsOpen ? (
                        <div className="m-arch-body">
                          <MobileGroupChatList
                            groups={tree.chats}
                            qKeys={qKeys}
                            stoppedKeys={tree.alertStoppedKeys}
                            retiredStoppedKeys={tree.retiredStoppedKeys}
                            liveOnline={live}
                            now={now}
                          />
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  {tree.old.length > 0 ? (
                    <div className="m-arch-block" data-testid="home-history-projects">
                      <button
                        type="button"
                        className="m-arch-row"
                        aria-expanded={histOpen}
                        data-testid="home-toggle-history-projects"
                        onClick={() => setHistOpen((v: boolean) => !v)}
                      >
                        <Archive className="m-arch-ico" aria-hidden="true" />
                        <span className="m-arch-lbl">历史专项</span>
                        <span className="m-arch-val short">{tree.old.length} 个</span>
                        {histOpen ? <ChevronDown className="m-arch-chev" aria-hidden="true" /> : <ChevronRight className="m-arch-chev" aria-hidden="true" />}
                      </button>
                      {histOpen ? (
                        <div className="m-arch-body m-arch-hist-list">
                          {tree.old.slice(0, HOME_HIST_PREVIEW_CAP).map((g: SideProject) => (
                            <MobileProjectTreeCard
                              key={g.p.key}
                              group={g}
                              qKeys={qKeys}
                              stoppedKeys={tree.alertStoppedKeys}
                              retiredStoppedKeys={tree.retiredStoppedKeys}
                              liveOnline={live}
                              now={now}
                              open={Boolean(histOpenMap[g.p.key])}
                              onToggleOpen={toggleHistCardOpen}
                              extraShown={projExtra[g.p.key] ?? 0}
                              onExpandMore={expandProjectMore}
                              onCollapseMore={collapseProjectMore}
                              savedTopicOrder={sideOrder.topics[g.p.key]}
                              historical
                            />
                          ))}
                          {tree.old.length > HOME_HIST_PREVIEW_CAP ? (
                            <Link to="/projects?tab=history" className="m-tree-more">
                              <span>查看全部 {tree.old.length} 个历史专项</span>
                              <ChevronRight aria-hidden="true" />
                            </Link>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  {tree.looseUnnumbered.length > 0 ? (
                    <div className="m-arch-block" data-testid="home-unnumbered">
                      <button
                        type="button"
                        className="m-arch-row"
                        aria-expanded={unnumberedOpen}
                        data-testid="home-toggle-unnumbered"
                        onClick={() => setUnnumberedOpen((v: boolean) => {
                          const nextOpen: boolean = !v;
                          if (!nextOpen) setUnnumberedCap(HOME_UNNUMBERED_CAP);
                          return nextOpen;
                        })}
                      >
                        <ListFilter className="m-arch-ico" aria-hidden="true" />
                        <span className="m-arch-lbl">其他未编号话题</span>
                        <span className="m-arch-val short">{tree.looseUnnumbered.length} 个</span>
                        {unnumberedOpen ? <ChevronDown className="m-arch-chev" aria-hidden="true" /> : <ChevronRight className="m-arch-chev" aria-hidden="true" />}
                      </button>
                      {unnumberedOpen ? (
                        <div className="m-arch-body">
                          {tree.looseUnnumbered.slice(0, unnumberedCap).map((t: SnapshotTopic) => {
                            const v = selectTopicView(t, { qKeys, stoppedKeys: tree.alertStoppedKeys, now, live });
                            return (
                              <MobileTopicTreeRow
                                key={t.key}
                                topic={t}
                                tone={v.tone}
                                calm
                                showDot={v.live || v.unreadResult}
                                stopped={v.stopped}
                                timeText={formatTopicRowTimeText(t, v, true, now)}
                                testIdPrefix="unnumbered-topic"
                              />
                            );
                          })}
                          {(() => {
                            const remaining: number = Math.max(0, tree.looseUnnumbered.length - unnumberedCap);
                            const maxCap: number = HOME_UNNUMBERED_CAP + MOBILE_INLINE_EXPAND_MAX;
                            const canInline: boolean = remaining > 0 && unnumberedCap < maxCap;
                            const showAll: boolean = !canInline && remaining > 0;
                            const canCollapse: boolean = unnumberedCap > HOME_UNNUMBERED_CAP;
                            if (!canInline && !showAll && !canCollapse) return null;
                            return (
                              <div className={`m-tree-foot${(canInline || showAll) && canCollapse ? ' is-split' : ''}`}>
                                {canInline ? (
                                  <button
                                    type="button"
                                    className="m-tree-more"
                                    data-testid="home-unnumbered-more"
                                    onClick={() => setUnnumberedCap((n: number) => Math.min(maxCap, n + GROUP_EXPAND_STEP))}
                                  >
                                    <span>
                                      展开其余 {remaining > GROUP_EXPAND_STEP + 1 ? `${GROUP_EXPAND_STEP} / ${remaining}` : remaining} 个
                                    </span>
                                    <ChevronDown aria-hidden="true" />
                                  </button>
                                ) : showAll ? (
                                  <Link to="/topics" className="m-tree-more" data-testid="home-unnumbered-all">
                                    <span>查看全部话题</span>
                                    <ChevronRight aria-hidden="true" />
                                  </Link>
                                ) : null}
                                {canCollapse ? (
                                  <button
                                    type="button"
                                    className={canInline || showAll ? 'm-tree-collapse short' : 'm-tree-more'}
                                    data-testid="home-unnumbered-collapse"
                                    onClick={() => setUnnumberedCap(HOME_UNNUMBERED_CAP)}
                                  >
                                    <span>{canInline || showAll ? '收起' : '收起未编号话题'}</span>
                                  </button>
                                ) : null}
                              </div>
                            );
                          })()}
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  <HomeAppsArchiveRow />

                  {activityItem ? (
                    <div className="m-arch-row-split" data-testid="home-activity-row">
                      <Link
                        to="/activity"
                        className="m-arch-row-main"
                        data-testid="home-quick-activity"
                        {...activityPress}
                      >
                        <Activity className="m-arch-ico" aria-hidden="true" />
                        <span className="m-arch-lbl">全部动态</span>
                        {activityItem.unread > 0 ? (
                          <span className="m-unread short is-muted" data-testid="lobby-activity-unread" aria-label={`${activityItem.unread} 条动态`}>
                            {activityItem.unread > 99 ? '99+' : activityItem.unread}
                          </span>
                        ) : null}
                      </Link>
                      <button
                        type="button"
                        className="m-tree-ico"
                        aria-label="全部动态操作"
                        onClick={openActivitySheet}
                      >
                        <MoreHorizontal aria-hidden="true" />
                      </button>
                    </div>
                  ) : null}

                  {allTopicsTotal > 0 ? (
                    <Link to="/topics" className="m-arch-row" data-testid="home-all-topics-link">
                      <Search className="m-arch-ico" aria-hidden="true" />
                      <span className="m-arch-lbl">全部话题</span>
                      <span className="m-arch-val short">{formatCount(allTopicsTotal)} 个</span>
                      <ChevronRight className="m-arch-chev" aria-hidden="true" />
                    </Link>
                  ) : null}

                  <HomeFeedbackArchiveRow />
                </div>
              </section>
            </div>
          )
        ) : filter === 'waiting' ? (
          <div className="m-home-filter-body" data-testid="lobby-feed">
            {counts.actTotal > 0 || hasOwnerSendDrafts || tidyActive ? (
              <>
                {counts.waiting.length > 0 ? (
                  <section className="m-home-sec" aria-label="待拍板" data-testid="board-decide-section">
                    <div className="m-layer-hd tone-decide">
                      <span className="m-layer-dot" aria-hidden="true" />
                      <span className="m-layer-lbl">待拍板</span>
                      <span className="m-layer-cnt short">{counts.waitingCount}</span>
                      <span className="m-layer-hint">等你确认或回答</span>
                    </div>
                    <div className="nb-actgrid m-home-cards">
                      {counts.waiting.map((t: SnapshotTopic) => (
                        <ActCard key={t.key} t={t} tone="waiting" q={qBy.get(t.key)} snap={snap} />
                      ))}
                    </div>
                  </section>
                ) : null}
                <div className="m-home-sec">
                  <TidyPanel />
                  <OwnerSendBoardPanel topics={allTopics} />
                </div>
                {counts.stoppedAndStuckCount > 0 ? (
                  <section className="m-home-sec" aria-label="报错停住" data-testid="board-stopped-section">
                    <div className="m-layer-hd tone-error">
                      <span className="m-layer-dot" aria-hidden="true" />
                      <span className="m-layer-lbl">报错停住</span>
                      <span className="m-layer-cnt short">{counts.stoppedAndStuckCount}</span>
                      <span className="m-layer-hint">停住了或可能卡住</span>
                    </div>
                    <div className="nb-actgrid m-home-cards">
                      {counts.stopped.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stopped" snap={snap} />)}
                      {counts.halted.map((p: SnapshotProject) => <HaltCard key={p.key} p={p} />)}
                      {counts.stuck.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stuck" snap={snap} />)}
                    </div>
                  </section>
                ) : null}
              </>
            ) : (
              <div className="m-lobby-empty">
                <b>现在没有要你处理的事</b>
                <span>有需要拍板或异常停住的任务会直接出现在这里。</span>
                <div className="m-empty-acts">
                  <button type="button" className="btn m-empty-cta" onClick={() => setFilter('all')}>
                    回到全部
                  </button>
                </div>
              </div>
            )}
          </div>
        ) : (
          <section className="m-feed m-home-filter-list" aria-label={filter === 'running' ? '在做列表' : '有结果列表'} data-testid="lobby-feed">
            {allEntries.length > 0 ? (
              <VirtualRows
                items={allEntries}
                scroller={scrollRef}
                estimate={estimateAllEntry}
                keyOf={homeEntryKey}
                gap={LOBBY_ROW_GAP}
                className="m-feed-virt"
                min={20}
                overscan={6}
                row={renderAllEntry}
              />
            ) : (
              <div className="m-lobby-empty">
                <b>{filter === 'running' ? '现在没有在做的任务' : '还没有没看的新结果'}</b>
                <span>切回「全部」可查看分组对话与全部进度。</span>
                <div className="m-empty-acts">
                  <button type="button" className="btn m-empty-cta" onClick={() => setFilter('all')}>
                    回到全部
                  </button>
                </div>
              </div>
            )}
          </section>
        )}
      </div>

      <Sheet open={railOpen} onClose={() => setRailOpen(false)} title="运行状态" className="m-rail-sheet">
        {railOpen ? <HomeRailSheetBody topics={allTopics} /> : null}
      </Sheet>

      <Sheet open={activitySheetOpen} onClose={() => setActivitySheetOpen(false)} title="全部动态">
        <div className="tm-list">
          <Link to="/activity" className="tm-item" onClick={() => setActivitySheetOpen(false)}>
            <Activity aria-hidden="true" />
            <span className="tm-item-tx">
              <span>打开全部动态</span>
              <span className="tm-item-sub">按时间线查看管家、负责人与话题全部动态</span>
            </span>
          </Link>
          <button
            type="button"
            className="tm-item"
            data-testid="lobby-activity-mark-read"
            onClick={() => {
              const floorAt: number = U.maxSnapRoomAt(snap);
              setActivitySheetOpen(false);
              if (floorAt <= 0) return;
              const mark: U.ReadMark = { key: '', at: floorAt };
              U.saveRoomMark('activity', mark);
              U.applyOptimisticRoomRead(qc, 'activity', mark, 0);
              U.scheduleRoomReadSync('activity', mark, {
                immediate: true,
                send: putRoomRead,
                onSuccess: () => toast.success('已将全部动态标为已读'),
                onError: () => toast.error('同步已读状态失败，稍后将自动重试'),
              });
            }}
          >
            <CheckCheck aria-hidden="true" />
            <span className="tm-item-tx">
              <span>全部标已读</span>
              <span className="tm-item-sub">清空全部动态未读数并跨端同步</span>
            </span>
          </button>
          <button
            type="button"
            className="tm-item"
            onClick={() => {
              copyActionLink(activityHref());
              setActivitySheetOpen(false);
            }}
          >
            <Link2 aria-hidden="true" />
            <span className="tm-item-tx">
              <span>复制链接</span>
            </span>
          </button>
        </div>
      </Sheet>
    </div>
  );
};

export default MobileLobbyPage;
