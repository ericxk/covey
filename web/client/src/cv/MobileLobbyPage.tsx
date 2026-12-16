import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { Activity, CheckCheck, ChevronDown, ChevronRight, ExternalLink, Gauge, LayoutGrid, Link2, MoreHorizontal, Pin, Plus, Search, Settings } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { QuestionView, SettingsDeviceRow, SettingsNodesPage, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useCatalogSummary, useSettings, useSnapshot, useSnapshotLive, useStats, useTidy } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { putRoomRead } from '@client/src/api/workbench';
import { Fold } from '@/components/ui/motion';
import { activityHref, copyActionLink, openPhoneAction, useActionCaps } from './actions';
import { Sheet } from './m/Sheet';
import * as U from './unread';
import { shortWhen, staleWords } from './format';
import { groupTo } from './groups';
import { buildMobileLobby, estimateLobbyRowHeight, LOBBY_FILTERS, sameLobbyRow, type LobbyFeedItem, type LobbyFilter, type LobbyPinnedItem } from './mobileLobby';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { pluginsSupported } from './plugins';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { Dot, useTick } from './ui';
import { STATES } from './look.gen';
import { ActCard, HaltCard, ResultRow, RunRow } from './Board';
import { BoardRail } from './BoardRail';
import { AutonomyCapsule } from './AutonomyCapsule';
import { MobileOfflineSlot } from './OfflineBar';
import { TidyPanel } from './Tidy';
import { failedRun, look as tidyLook } from './tidyData';
import { OwnerSendBoardPanel } from './OwnerSendCard';
import { useStoppedBg, visibleBg } from './BgCommandBits';
import { useCancelled } from './LaterBits';
import { revisitMark } from './laterWords';
import { machineRows } from './railData';
import { projectResultTopic } from './projectData';
import { isLeadTopic, openQuestionKeys, openQuestionMap, partitionResultTopics, selectTopicDelivery, type SelectedDeliveryView } from './topicSelectors';
import { formatCount } from './boardLedger';
import { computeAllTopicsTotal } from '@client/src/data/catalogData';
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

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 10;
const LOBBY_ROW_GAP = 8;
const LAYER_HD_HEIGHT = 30;
const LAYER_HD_ERROR_HEIGHT = 40;
const RESULT_ROW_HEIGHT = 76;
const RUN_ROW_HEIGHT = 76;
const HOME_ACT_PREVIEW_CAP = 3;
const HOME_RESULT_PREVIEW_CAP = 4;
const HOME_RUN_PREVIEW_CAP = 5;

interface HomeLayerSection {
  key: 'live' | 'shipping' | 'other';
  label: string;
  hint: string;
  tone: 'live' | 'shipping' | 'other';
  count: number;
  heldCount: number;
}

type HomeListEntry =
  | { kind: 'row'; key: string; item: LobbyFeedItem }
  | { kind: 'result'; key: string; topic: SnapshotTopic; delivery: SelectedDeliveryView }
  | { kind: 'run'; key: string; topic: SnapshotTopic; project?: SnapshotProject }
  | { kind: 'layer-hd'; key: string; section: HomeLayerSection };

const homeEntryKey = (entry: HomeListEntry): string => entry.key;

type HomeActPreviewItem =
  | { kind: 'topic'; key: string; topic: SnapshotTopic; tone: 'waiting' | 'stopped' | 'stuck'; q?: QuestionView }
  | { kind: 'halted'; key: string; project: SnapshotProject };

/** 长按 500ms 唤起手机公共操作面板（与桌面右键菜单共享 cv/actions.ts） */
function useRowLongPress(onFire: (() => void) | null) {
  const timer = useRef<number>(0);
  const start = useRef<{ x: number; y: number } | null>(null);
  const fired = useRef<boolean>(false);
  const clear = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
    start.current = null;
  };
  return {
    onTouchStart: (e: React.TouchEvent): void => {
      if (!onFire) return;
      const t = e.touches[0];
      if (!t) return;
      fired.current = false;
      start.current = { x: t.clientX, y: t.clientY };
      timer.current = window.setTimeout(() => {
        timer.current = 0;
        fired.current = true;
        onFire();
      }, LONG_PRESS_MS);
    },
    onTouchMove: (e: React.TouchEvent): void => {
      const s = start.current;
      const t = e.touches[0];
      if (!s || !t) return;
      if (Math.abs(t.clientX - s.x) > LONG_PRESS_SLOP || Math.abs(t.clientY - s.y) > LONG_PRESS_SLOP) clear();
    },
    onTouchEnd: clear,
    onTouchCancel: clear,
    onClick: (e: React.MouseEvent): void => {
      if (fired.current) {
        fired.current = false;
        e.preventDefault();
      }
    },
  };
}

// 行都包 memo（sameLobbyRow）：大厅在保活池里藏起、露出（PaneActiveContext 变了）、外壳重画、快照刷新时，这一行没变就不跟着重画
const PinnedRow = React.memo(function PinnedRow({ item }: { item: LobbyPinnedItem }) {
  const press = useRowLongPress(() => openPhoneAction({ kind: 'topic', topic: item.topic }));
  const replaceWord: boolean = Boolean(item.deliveryPhase) && (item.tone === 'result' || item.tone === 'done');
  return (
    <Link
      to={item.to}
      className="m-pin-row"
      data-testid={`pin-row-${item.number ? `T${item.number}` : item.key}`}
      {...press}
    >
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

const FeedRow = React.memo(function FeedRow({
  item,
  timeText,
  onActivityAction,
  rowProps,
  errorCard,
  layerKey,
}: {
  item: LobbyFeedItem;
  timeText: string;
  onActivityAction?: () => void;
  rowProps?: RowProps | null;
  errorCard?: boolean;
  layerKey?: string;
}) {
  const openAction: (() => void) | null = item.kind === 'butler'
    ? () => openPhoneAction({ kind: 'butler' })
    : item.kind === 'activity' && onActivityAction
      ? onActivityAction
      : item.kind === 'project' && item.project
        ? () => openPhoneAction({ kind: 'project', project: item.project! })
        : item.kind === 'topic' && item.topic
          ? () => openPhoneAction({ kind: 'topic', topic: item.topic! })
          : null;
  const press = useRowLongPress(openAction);
  const cardClass = `m-feed-card${errorCard ? ' is-error-card' : ''}${item.deliveryHeld ? ' is-held-card' : ''}`;
  return (
    <div ref={rowProps?.ref} data-index={rowProps?.['data-index']} className={cardClass} data-lobby-layer={layerKey}>
      <Link
        to={item.to}
        className="m-feed-row"
        data-testid={`lobby-row-${item.kind === 'topic' && item.number ? `T${item.number}` : item.key}`}
        {...press}
      >
        {item.kind === 'activity' ? (
          <span className="m-av-activity-mark" aria-hidden="true">
            <Activity strokeWidth={1.8} />
          </span>
        ) : item.avatar ? (
          <span className="m-av-wrap">
            <RoleAvatar name={item.avatar} size={40} lazy />
          </span>
        ) : (
          <span className="m-av-topic-mark" aria-hidden="true">
            <Dot tone={item.tone} />
            {item.number ? <TopicBadge number={item.number} /> : null}
          </span>
        )}
        <div className="m-row-body">
          <div className="m-row-top">
            <div className="m-row-title">{item.name}</div>
            {timeText ? <span className="m-row-time short">{timeText}</span> : null}
          </div>
          <div className="m-row-sub">
            <span className="m-row-preview">{item.preview}</span>
            <span className="m-row-tail">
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
              {item.word && !(Boolean(item.deliveryPhase) && (item.tone === 'result' || item.tone === 'done')) ? (
                <span className={`m-st-word short tone-${item.tone}`}>{item.word}</span>
              ) : null}
              {item.unread > 0 ? (
                <span
                  className={`m-unread short${item.unreadTone === 'muted' ? ' is-muted' : ''}`}
                  data-testid={item.kind === 'activity' ? 'lobby-activity-unread' : item.kind === 'butler' ? 'lobby-butler-unread' : undefined}
                  aria-label={`${item.unread} 条待看`}
                >
                  {item.unread > 99 ? '99+' : item.unread}
                </span>
              ) : null}
            </span>
          </div>
        </div>
      </Link>
      {openAction ? (
        <button
          type="button"
          className="m-row-more"
          aria-label={`${item.name} 更多操作`}
          onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
            e.preventDefault();
            e.stopPropagation();
            openAction();
          }}
        >
          <MoreHorizontal aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}, sameLobbyRow);

/** 手机首页页头副文案：保活隐藏时停订同步时刻，平时展示摘要或停推提醒 */
const HomeMobileSyncLive: React.FC<{ live: boolean; summary: string }> = ({ live, summary }) => {
  const syncedAtIso: string | null = useSyncedAt();
  const now: number = useTick(30000);
  const stale: string = live ? staleWords(syncedAtIso, now * 1000) : '';
  const text: string = !live ? '正在同步…' : (stale || summary);
  return <span className={`m-hdr-sub${stale ? ' is-stale' : ''}`}>{text}</span>;
};

const HomeMobileSync: React.FC<{ live: boolean; summary: string }> = ({ live, summary }) => {
  const paneActive: boolean = usePaneActive();
  return paneActive ? <HomeMobileSyncLive live={live} summary={summary} /> : <span className="m-hdr-sub" aria-hidden="true" />;
};

/** 手机首页 44px 快捷条（随正文滚动，不占固定头）：管家 / 全部动态 / 已装应用 / 运行状态 */
const HomeQuickStrip: React.FC<{
  butlerItem: LobbyFeedItem | null;
  activityItem: LobbyFeedItem | null;
  onActivityLongPress: () => void;
  railDotTone: 'err' | 'brand' | null;
  onOpenRail: () => void;
}> = ({ butlerItem, activityItem, onActivityLongPress, railDotTone, onOpenRail }) => {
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

  const butlerPress = useRowLongPress(butlerItem ? () => openPhoneAction({ kind: 'butler' }) : null);
  const activityPress = useRowLongPress(onActivityLongPress);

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
      <div className="m-quick-bar" role="region" aria-label="快捷入口" data-testid="mobile-home-quick-strip">
        <div className="m-quick-strip" data-hscroll="">
          {butlerItem ? (
            <Link
              to="/butler"
              className="m-quick-chip"
              data-testid="home-quick-butler"
              {...butlerPress}
            >
              <RoleAvatar name="butler" size={20} lazy />
              <span>管家</span>
              {butlerItem.unread > 0 ? (
                <span className="m-unread short" data-testid="lobby-butler-unread" aria-label={`${butlerItem.unread} 条待看`}>
                  {butlerItem.unread > 99 ? '99+' : butlerItem.unread}
                </span>
              ) : null}
            </Link>
          ) : null}
          {activityItem ? (
            <Link
              to="/activity"
              className="m-quick-chip"
              data-testid="home-quick-activity"
              {...activityPress}
            >
              <Activity aria-hidden="true" />
              <span>全部动态</span>
              {activityItem.unread > 0 ? (
                <span className="m-unread short is-muted" data-testid="lobby-activity-unread" aria-label={`${activityItem.unread} 条动态`}>
                  {activityItem.unread > 99 ? '99+' : activityItem.unread}
                </span>
              ) : null}
            </Link>
          ) : null}
          {part.top.map((app: WorkbenchAppItem) => {
            if (app.template === 'external_link' && app.externalUrl) {
              return (
                <a
                  key={app.key}
                  href={app.externalUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="m-quick-chip"
                  data-testid={`mobile-app-chip-${app.pluginId}-${app.entryId}`}
                >
                  <WorkbenchIcon name={app.icon} />
                  <span>{app.shortTitle}</span>
                  {renderBadge(app)}
                  <ExternalLink aria-hidden="true" />
                </a>
              );
            }
            return (
              <Link
                key={app.key}
                to={app.route}
                className="m-quick-chip"
                data-testid={`mobile-app-chip-${app.pluginId}-${app.entryId}`}
              >
                <WorkbenchIcon name={app.icon} />
                <span>{app.shortTitle}</span>
                {renderBadge(app)}
              </Link>
            );
          })}
          {part.hidden.length > 0 ? (
            <button
              type="button"
              className="m-quick-chip"
              aria-haspopup="dialog"
              aria-expanded={sheetOpen}
              data-testid="mobile-apps-all-btn"
              onClick={() => setSheetOpen(true)}
            >
              <LayoutGrid aria-hidden="true" />
              <span>全部应用 {ordered.length}</span>
              {part.bubbledBadge ? (
                <span
                  className={`side-apps-bubble tone-${part.bubbledBadge.tone}`}
                  title={part.bubbledBadge.summary}
                  aria-label={part.bubbledBadge.summary}
                />
              ) : null}
            </button>
          ) : null}
          <button
            type="button"
            className="m-quick-chip"
            aria-haspopup="dialog"
            data-testid="home-rail-btn"
            onClick={onOpenRail}
          >
            <Gauge aria-hidden="true" />
            <span>运行状态</span>
            {railDotTone ? <span className={`m-quick-dot tone-${railDotTone}`} aria-hidden="true" /> : null}
          </button>
        </div>
      </div>

      {part.hidden.length > 0 ? (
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
      ) : null}
    </>
  );
};

/** 仅在打开「运行状态」底抽屉时挂载，避免首页冷启多发 /api/stats 与额度轮询 */
const HomeRailSheetBody: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const { data: st } = useStats();
  return (
    <div className="m-rail-sheet-body" data-testid="home-rail-sheet-body">
      <BoardRail st={st} topics={topics} />
    </div>
  );
};

/** 手机一级「首页」（合并原看板就地操作与消息大厅）：顶栏 + 4 状态胶囊 + 行内离线槽 + 44px 快捷条 + 要处理/有结果/在做/最近对话 + 运行状态底抽屉 */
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
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();
  const [groupsOpen, setGroupsOpen] = useState<boolean>(false);
  const [pinnedOpen, setPinnedOpen] = useState<boolean>(false);
  const [activitySheetOpen, setActivitySheetOpen] = useState<boolean>(false);
  const [railOpen, setRailOpen] = useState<boolean>(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);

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
  const openActivitySheet = useCallback((): void => setActivitySheetOpen(true), []);
  const openRailSheet = useCallback((): void => setRailOpen(true), []);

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
  const logoChars: number = useMemo(
    () => allTopics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4),
    [allTopics],
  );

  // 运行状态红/蓝小点：仅读已缓存的快照与设置，零额外请求
  const railDotTone: 'err' | 'brand' | null = useMemo(() => {
    const rawNodes = settings?.data?.nodes;
    const nodesPage = rawNodes && !('error' in rawNodes) ? (rawNodes as SettingsNodesPage) : null;
    const mRows = machineRows(nodesPage?.rows as SettingsDeviceRow[] | undefined);
    if (mRows.some((r) => r.dot === 'down' || r.dot === 'tight')) return 'err';
    const hasBg: boolean = allTopics.some((t: SnapshotTopic) => visibleBg(t, goneBg).length > 0);
    const hasRevisit: boolean = allTopics.some((t: SnapshotTopic) => Boolean(t.revisit) && !cancelledRev.has(revisitMark(t.key, t.revisit!.set_at)));
    return hasBg || hasRevisit ? 'brand' : null;
  }, [settings?.data?.nodes, allTopics, goneBg, cancelledRev]);

  // 有结果条目与三层分桶（全部预览与「有结果」全量共用同一口径）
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

  // 单 VirtualRows 列表条目（最近对话 / 在做 / 有结果共用，不按分区挂多个虚拟列表）
  const allEntries: HomeListEntry[] = useMemo(() => {
    if (!view) return [];
    if (filter === 'all') {
      return view.recentTopics.map((item: LobbyFeedItem): HomeListEntry => ({ kind: 'row', key: item.key, item }));
    }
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

  const estimateAllEntry = useCallback(
    (entry: HomeListEntry): number => {
      if (entry.kind === 'layer-hd') return entry.section.heldCount > 0 ? LAYER_HD_ERROR_HEIGHT : LAYER_HD_HEIGHT;
      if (entry.kind === 'result') return RESULT_ROW_HEIGHT;
      if (entry.kind === 'run') return RUN_ROW_HEIGHT;
      return estimateLobbyRowHeight(entry.item, now);
    },
    [now],
  );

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
      if (entry.kind === 'row') {
        return (
          <FeedRow
            item={entry.item}
            timeText={entry.item.at ? shortWhen(entry.item.at, now) : ''}
            onActivityAction={entry.item.kind === 'activity' ? openActivitySheet : undefined}
            rowProps={p}
          />
        );
      }
      return null;
    },
    [snap, qKeys, now, openActivitySheet],
  );

  // 桌面访问 /lobby 直接回到主工作台看板
  if (desktop) return <Navigate to="/" replace />;
  if (!snap || !view) return null;

  const { counts, filterCounts, pinned, butlerItem, activityItem, recentTopics, groups } = view;
  const showNew: boolean = settings?.data ? caps.canLaunch : true;
  const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
  const settingsAria: string = hasSettingsDot
    ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
    : '设置';

  const headerSub: string = counts.actTotal || counts.runningCount
    ? `${counts.actTotal} 要处理 · ${counts.runningCount} 在做`
    : counts.unreadResults
      ? `${counts.unreadResults} 个有结果`
      : '暂无待处理';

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
  const runPreview: SnapshotTopic[] = counts.running.slice(0, HOME_RUN_PREVIEW_CAP);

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
  const isTrulyEmpty: boolean = filter === 'all'
    && counts.actTotal === 0
    && !hasOwnerSendDrafts
    && !tidyActive
    && counts.unreadResults === 0
    && counts.runningCount === 0
    && pinned.length === 0
    && recentTopics.length === 0;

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
          <AutonomyCapsule compact hideWhenManual />
          <HomeMobileSync live={live} summary={headerSub} />
        </div>
        <div className="m-hdr-right">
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
        <HomeQuickStrip
          butlerItem={butlerItem}
          activityItem={activityItem}
          onActivityLongPress={openActivitySheet}
          railDotTone={railDotTone}
          onOpenRail={openRailSheet}
        />

        {filter === 'all' ? (
          <>
            {pinned.length > 0 ? (
              <section className="m-pinned-stack" aria-label="置顶" data-testid="lobby-pinned">
                <button
                  type="button"
                  className="m-sec-hd m-pin-toggle"
                  aria-expanded={pinnedOpen || pinned.length <= 1}
                  onClick={() => setPinnedOpen((v: boolean) => !v)}
                >
                  <Pin aria-hidden="true" />
                  <span>置顶</span>
                  <span>{pinned.length}</span>
                  {pinned.length > 1 ? (
                    <ChevronRight className={`m-pin-chev${pinnedOpen ? ' is-open' : ''}`} aria-hidden="true" />
                  ) : null}
                </button>
                <Fold open={pinnedOpen || pinned.length <= 1}>
                  <div className="m-pin-list">
                    {pinned.map((p: LobbyPinnedItem) => (
                      <PinnedRow key={p.key} item={p} />
                    ))}
                  </div>
                </Fold>
              </section>
            ) : null}

            {counts.actTotal > 0 || hasOwnerSendDrafts ? (
              <section className="m-home-sec" aria-label="要处理" data-testid="home-act-section">
                <div className="m-home-sech">
                  <span className="m-home-sec-dot tone-waiting" aria-hidden="true" />
                  <h2>要处理</h2>
                  {counts.actTotal > 0 ? <em className="m-home-sec-n short">{counts.actTotal}</em> : null}
                  {extraActCount > 0 ? (
                    <button type="button" className="m-home-sec-all short" onClick={() => setFilter('waiting')}>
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
                {extraActCount > 0 ? (
                  <button
                    type="button"
                    className="m-home-more-btn"
                    data-testid="home-act-more"
                    onClick={() => setFilter('waiting')}
                  >
                    <span>查看其余 {extraActCount} 项待处理</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                ) : null}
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
                    <button type="button" className="m-home-sec-all short" onClick={() => setFilter('result')}>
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
                {counts.unreadResults > resultPreview.length ? (
                  <button
                    type="button"
                    className="m-home-more-btn"
                    data-testid="home-result-more"
                    onClick={() => setFilter('result')}
                  >
                    <span>查看全部 {counts.unreadResults} 个结果</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                ) : null}
              </section>
            ) : null}

            {runPreview.length > 0 ? (
              <section className="m-home-sec" aria-label="在做" data-testid="home-running-section">
                <div className="m-home-sech">
                  <span className="m-home-sec-dot tone-running" aria-hidden="true" />
                  <h2>{STATES.running.heading}</h2>
                  <em className="m-home-sec-n short">{counts.runningCount}</em>
                  {counts.runningCount > runPreview.length ? (
                    <button type="button" className="m-home-sec-all short" onClick={() => setFilter('running')}>
                      全部
                      <ChevronRight aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
                <div className="nb-rows m-home-cards">
                  {runPreview.map((t: SnapshotTopic) => (
                    <RunRow key={t.key} t={t} p={t.project_key ? projectMap.get(t.project_key) : undefined} qKeys={qKeys} />
                  ))}
                </div>
                {counts.runningCount > runPreview.length ? (
                  <button
                    type="button"
                    className="m-home-more-btn"
                    data-testid="home-running-more"
                    onClick={() => setFilter('running')}
                  >
                    <span>查看全部 {counts.runningCount} 个在做</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                ) : null}
              </section>
            ) : null}

            {isTrulyEmpty ? (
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
            ) : recentTopics.length > 0 ? (
              <section className="m-feed m-home-recent" aria-label="最近对话" data-testid="lobby-feed">
                <div className="m-home-sech m-home-sech-in">
                  <h2>最近对话</h2>
                  <em className="m-home-sec-n short">{recentTopics.length}</em>
                </div>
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
              </section>
            ) : null}

            {groups.length > 0 ? (
              <section className="m-fold-sec" aria-label="群聊" data-testid="lobby-groups">
                <button
                  type="button"
                  className="m-fold-hd"
                  aria-expanded={groupsOpen}
                  data-testid="lobby-toggle-groups"
                  onClick={() => setGroupsOpen((v: boolean) => !v)}
                >
                  <span>群聊（{groups.length}）</span>
                  {groupsOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                </button>
                {groupsOpen ? (
                  <div className="m-feed">
                    {groups.map((g) => (
                      <Link key={g.key} to={groupTo(g.key)} className="m-pin-row">
                        <span className="m-tcode short">#</span>
                        <span className="m-pin-title">{g.name}</span>
                        <span className="m-row-time short">{g.topics.length} 个话题</span>
                      </Link>
                    ))}
                  </div>
                ) : null}
              </section>
            ) : null}

            {allTopicsTotal > 0 ? (
              <div className="m-lobby-foot-link">
                <Link to="/topics" className="m-foot-go" data-testid="home-all-topics-link">
                  <span>全部话题 {formatCount(allTopicsTotal)} 个</span>
                  <ChevronRight aria-hidden="true" />
                </Link>
              </div>
            ) : null}
          </>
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
                <span>切回「全部」可查看所有对话与进度。</span>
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
