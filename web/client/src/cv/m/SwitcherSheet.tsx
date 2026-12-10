/** 方向 B 方案 A 底部切换面板（SwitcherSheet）：
 *  85% 可视高、无框扁平发丝线，自上而下 5 区：
 *  1) 最近打开（横滑轻胶囊，读写 workTabs.ts 同源数据）；
 *  2) 要你处理 N（44px 行，首条等你暖橙轻底）；
 *  3) 专项与管家（置顶管家 + 复用 sideGroupTopics.ts / sidePrefs.ts 活跃专项树，原地展开与 +25 渐进）；
 *  4) 群聊与独立话题；
 *  5) 吸底 60px 拇指区固定栏（16px 搜索框原地切换 QuickSwitch 实时过滤、无 Esc 键帽 + 无框「看板」「设置」按钮）。
 *  长按管家/专项/话题行呼出共用 PhoneActionSheet（cv/actions.ts）。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  ChevronRight,
  Clock,
  FileText,
  FolderKanban,
  History,
  LayoutDashboard,
  LayoutGrid,
  Plus,
  RotateCw,
  Search,
  Settings,
  StickyNote,
  X,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import {
  openPhoneAction,
  projectActionFlags,
  useActionCaps,
  type PhoneActionTarget,
} from '../actions';
import { sideGroups, type SideGroup } from '../groups';
import { byNumberDesc, byRecent, setPref, toneWord, type ToneKey } from '../lib';
import { Marked } from '../Marked';
import { asks, isHalted, leadOf, stoppedSet } from '../projectData';
import type { QuickItem } from '../quickSwitch';
import { useQuickSwitchSearch, type ScopeChipOption } from '../QuickSwitch';
import { RoleAvatar, TopicBadge } from '../RoleAvatar';
import { usePending, useUpgradeMark } from '../shellNav';
import {
  activeStoppedKeys,
  GROUP_EXPAND_STEP,
  isLiveTopic,
  leadActivity,
  markStoppedTopicSeen,
  projectGroupCounts,
  quickRerunAction,
  resolveRetiredStoppedKeys,
  retireProjectGroupCounts,
  selectGroupTopics,
  sortHotTopics,
  stoppedFailureSig,
  useStoppedSeenMap,
} from '../sideGroupTopics';
import { sendOp } from '../sendOp';
import { applySavedOrder, sortSideTopics, useSideOrder, useSideTopicSort } from '../sidePrefs';
import { openQuestionKeys, selectProjectSteadyAt, selectTopicSteadyAt, selectTopicView } from '../topicSelectors';
import { useTick } from '../ui';
import { parseWorkRoute, tabId, tabPath, useWorkTabs, type WorkTab } from '../workTabs';
import { parseDocKey, resolveDocDisplayMeta } from '../docRoute';
import { getArtifactMeta, useDocCacheVersion } from '../docCache';
import { getCanvasMeta } from '../canvasStore';
import { HScroll } from './HScroll';
import { Sheet } from './Sheet';
import {
  closeSwitcher,
  getSwitcherFocusSeq,
  openSwitcher,
  toggleSwitcher,
  useSwitcherOpen,
} from './switcherStore';

export { closeSwitcher, openSwitcher, toggleSwitcher, useSwitcherOpen };

/* ---------- 触屏长按 500ms 呼出共用操作面板（组件级 useRef 托管定时器，轮询重渲染与卸载不泄漏） ---------- */

interface LongPressHandlers {
  onPointerDown: (e: React.PointerEvent) => void;
  onPointerMove: (e: React.PointerEvent) => void;
  onPointerUp: () => void;
  onPointerCancel: () => void;
  onClickCapture: (e: React.MouseEvent) => void;
  onContextMenu: (e: React.MouseEvent) => void;
}

function useLongPress(target: PhoneActionTarget | undefined): Partial<LongPressHandlers> {
  const timerRef = useRef<number>(0);
  const firedRef = useRef<boolean>(false);
  const startRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });
  const targetRef = useRef<PhoneActionTarget | undefined>(target);
  targetRef.current = target;

  useEffect(() => () => {
    if (timerRef.current) {
      window.clearTimeout(timerRef.current);
      timerRef.current = 0;
    }
  }, []);

  const clear = (): void => {
    if (timerRef.current) {
      window.clearTimeout(timerRef.current);
      timerRef.current = 0;
    }
  };

  return useMemo<Partial<LongPressHandlers>>(() => {
    if (!target) return {};
    return {
      onPointerDown: (e: React.PointerEvent): void => {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        firedRef.current = false;
        startRef.current = { x: e.clientX, y: e.clientY };
        clear();
        timerRef.current = window.setTimeout(() => {
          timerRef.current = 0;
          firedRef.current = true;
          if (targetRef.current) openPhoneAction(targetRef.current);
        }, 500);
      },
      onPointerMove: (e: React.PointerEvent): void => {
        if (!timerRef.current) return;
        if (Math.hypot(e.clientX - startRef.current.x, e.clientY - startRef.current.y) > 10) clear();
      },
      onPointerUp: (): void => clear(),
      onPointerCancel: (): void => clear(),
      onClickCapture: (e: React.MouseEvent): void => {
        if (firedRef.current) {
          firedRef.current = false;
          e.preventDefault();
          e.stopPropagation();
        }
      },
      onContextMenu: (e: React.MouseEvent): void => {
        if (!targetRef.current) return;
        e.preventDefault();
        clear();
        openPhoneAction(targetRef.current);
      },
    };
  }, [Boolean(target)]);
}

const QS_ICONS: Record<QuickItem['kind'], React.ReactNode> = {
  topic: null,
  project: <FolderKanban aria-hidden="true" />,
  app: <LayoutGrid aria-hidden="true" />,
  page: <LayoutGrid aria-hidden="true" />,
  memory: <StickyNote aria-hidden="true" />,
  turn: <FileText aria-hidden="true" />,
  archive: <History aria-hidden="true" />,
  all: <Search aria-hidden="true" />,
};

interface AskRowItem {
  id: string;
  to: string;
  title: string;
  number?: number;
  avatar?: string;
  tone: 'waiting' | 'stopped' | 'stuck';
  word: string;
  target?: PhoneActionTarget;
}

interface SwitcherProjectGroup {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  lead: SnapshotTopic | undefined;
  waiting: number;
  stopped: number;
  stuck: number;
  running: number;
  quiet: boolean;
  steady: number;
  last: number;
}

function buildAskRows(
  snap: SnapshotResponse,
  found: ReturnType<typeof asks>,
  snapLive: boolean,
  retiredStoppedKeys: ReadonlySet<string>,
): AskRowItem[] {
  const stuckList = snapLive ? found.stuck : [];
  const seen = new Set<string>();
  const out: AskRowItem[] = [];

  for (const t of found.waiting) {
    const isButler: boolean = Boolean(snap.butler_key && t.key === snap.butler_key);
    const to: string = isButler
      ? '/butler'
      : t.kind === 'lead' && t.project_key
        ? `/projects/${encodeURIComponent(t.project_key)}`
        : `/topics/${encodeURIComponent(t.key)}`;
    if (seen.has(to)) continue;
    seen.add(to);
    const proj = t.kind === 'lead' && t.project_key ? snap.projects.find((p: SnapshotProject) => p.key === t.project_key) : undefined;
    out.push({
      id: `w:${t.key}`,
      to,
      title: isButler ? '管家' : proj ? proj.title : (t.title || '等你'),
      number: t.kind === 'topic' ? t.number : undefined,
      avatar: isButler ? 'butler' : proj?.avatar,
      tone: 'waiting',
      word: '等你',
      target: isButler ? { kind: 'butler' } : t.kind === 'topic' ? { kind: 'topic', topic: t } : proj ? { kind: 'project', project: proj } : undefined,
    });
  }
  for (const prop of found.proposals) {
    const id = `prop:${prop.id}`;
    if (seen.has(id)) continue;
    seen.add(id);
    out.push({
      id,
      to: '/',
      title: prop.headline || '整理专项建议',
      tone: 'waiting',
      word: '等你',
    });
  }
  for (const p of found.projects) {
    const to = `/projects/${encodeURIComponent(p.key)}`;
    if (seen.has(to)) continue;
    seen.add(to);
    out.push({
      id: `p:${p.key}`,
      to,
      title: p.title,
      avatar: p.avatar,
      tone: 'stopped',
      word: '停住了',
      target: { kind: 'project', project: p },
    });
  }
  for (const t of found.stopped) {
    if (retiredStoppedKeys.has(t.key)) continue;
    const to = `/topics/${encodeURIComponent(t.key)}`;
    if (seen.has(to)) continue;
    seen.add(to);
    out.push({
      id: `s:${t.key}`,
      to,
      title: t.title || '未命名话题',
      number: t.number,
      tone: 'stopped',
      word: '停住了',
      target: { kind: 'topic', topic: t },
    });
  }
  for (const t of stuckList) {
    const to = `/topics/${encodeURIComponent(t.key)}`;
    if (seen.has(to)) continue;
    seen.add(to);
    out.push({
      id: `k:${t.key}`,
      to,
      title: t.title || '未命名话题',
      number: t.number,
      tone: 'stuck',
      word: '可能卡住',
      target: { kind: 'topic', topic: t },
    });
  }
  return out;
}

const SwitcherAskRow: React.FC<{ row: AskRowItem; first: boolean }> = ({ row, first }) => {
  const lp = useLongPress(row.target);
  return (
    <Link
      to={row.to}
      className={`sw-row${first && row.tone === 'waiting' ? ' ask-first' : ''}`}
      data-testid="switcher-ask-row"
      onClick={closeSwitcher}
      {...lp}
    >
      <span className={`sw-dot ${row.tone}`} aria-hidden="true" />
      {row.avatar ? <RoleAvatar name={row.avatar} size={18} /> : null}
      {row.number ? <TopicBadge number={row.number} /> : null}
      <span className="sw-row-t">{row.title}</span>
      <span className={`sw-tag ${row.tone}`}>{row.word}</span>
    </Link>
  );
};

const SwitcherProjectRow: React.FC<{
  g: SwitcherProjectGroup;
  isCurrentProj: boolean;
  isOpen: boolean;
  canNewTopic: boolean;
  onToggle: () => void;
  children?: React.ReactNode;
}> = ({ g, isCurrentProj, isOpen, canNewTopic, onToggle, children }) => {
  const base = `/projects/${encodeURIComponent(g.p.key)}`;
  const actCount: number = g.waiting + g.stopped + g.stuck + (isHalted(g.p) ? 1 : 0);
  const metaText: string = g.waiting > 0
    ? `${g.waiting} 等你`
    : actCount > 0
      ? `${actCount} 待处理`
      : g.running > 0
        ? `${g.running} 活跃`
        : g.topics.length > 0
          ? `${g.topics.length}`
          : '';
  const lp = useLongPress({ kind: 'project', project: g.p });
  return (
    <div data-testid="switcher-project-group">
      <div className="sw-grp-line">
        <Link
          to={base}
          className={`sw-grp-link${isCurrentProj ? ' on' : ''}`}
          data-testid="switcher-project-link"
          onClick={closeSwitcher}
          {...lp}
        >
          <RoleAvatar name={g.p.avatar} size={22} />
          <span className="sw-row-t">{g.p.title}</span>
          {metaText ? <span className={`sw-grp-meta${actCount > 0 ? ' warn' : ''}`}>{metaText}</span> : null}
        </Link>
        {canNewTopic ? (
          <Link
            to={`/new?project=${encodeURIComponent(g.p.key)}`}
            className="sw-grp-btn"
            aria-label={`在「${g.p.title}」新建话题`}
            data-testid="switcher-project-new"
            onClick={closeSwitcher}
          >
            <Plus aria-hidden="true" />
          </Link>
        ) : null}
        {g.topics.length > 0 ? (
          <button
            type="button"
            className={`sw-grp-btn${isOpen ? ' open' : ''}`}
            aria-label={isOpen ? `收起「${g.p.title}」子话题` : `展开「${g.p.title}」子话题`}
            aria-expanded={isOpen}
            data-testid="switcher-project-expand"
            onClick={onToggle}
          >
            <ChevronRight className="sw-chev" aria-hidden="true" />
          </button>
        ) : null}
      </div>
      {children}
    </div>
  );
};

const SwitcherTopicRow: React.FC<{
  t: SnapshotTopic;
  activeKey: string;
  stoppedKeys: ReadonlySet<string>;
  retiredStoppedKeys: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  snapLive: boolean;
  calm?: boolean;
}> = ({ t, activeKey, stoppedKeys, retiredStoppedKeys, qKeys, snapLive, calm = false }) => {
  const qc = useQueryClient();
  const [rerunning, setRerunning] = useState<boolean>(false);
  const lp = useLongPress({ kind: 'topic', topic: t });
  const v = selectTopicView(t, { qKeys, live: snapLive });
  const isStopped: boolean = stoppedKeys.has(t.key);
  const isRetired: boolean = retiredStoppedKeys.has(t.key);
  const tn: ToneKey = isStopped ? 'stopped' : v.tone;
  const loud: boolean = tn === 'waiting' || tn === 'stopped' || tn === 'stuck' || tn === 'running' || tn === 'result';
  const rerun = isStopped ? quickRerunAction(t) : null;
  const to = `/topics/${encodeURIComponent(t.key)}`;
  const active: boolean = activeKey === t.key;
  const rowLink = (
    <Link
      to={to}
      className={`sw-row${active ? ' on' : ''}${calm ? ' calm' : ''}`}
      data-testid="switcher-topic-row"
      data-retired-stopped={isRetired ? '1' : undefined}
      onClick={() => {
        if (isStopped) markStoppedTopicSeen(t.key, stoppedFailureSig(t));
        closeSwitcher();
      }}
      {...lp}
    >
      {t.number ? <TopicBadge number={t.number} /> : <span className={`sw-dot ${tn}`} aria-hidden="true" />}
      <span className="sw-row-t">{t.title || '未命名话题'}</span>
      {loud ? <span className={`sw-tag ${tn}`}>{toneWord(tn)}</span> : null}
    </Link>
  );
  if (!rerun) return rowLink;
  return (
    <div className="sw-row-line">
      {rowLink}
      <button
        type="button"
        className="sw-rerun-btn"
        disabled={rerunning}
        aria-label={`${t.title || '话题'} ${rerun.label}`}
        title={rerun.label}
        data-testid="switcher-topic-rerun"
        onClick={() => {
          if (rerunning) return;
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
        }}
      >
        <RotateCw aria-hidden="true" />
      </button>
    </div>
  );
};

const SwitcherBody: React.FC = () => {
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const now: number = useTick(60000);
  const workTabs: readonly WorkTab[] = useWorkTabs();
  const sideOrder = useSideOrder();
  const topicSort = useSideTopicSort();
  const caps = useActionCaps();
  const pending = usePending();
  const upMark: string = useUpgradeMark();

  const searchInputRef = useRef<HTMLInputElement>(null);
  const composing = useRef<boolean>(false);
  const qs = useQuickSwitchSearch('all', true);
  const searching: boolean = qs.q.trim().length > 0 || qs.scope !== 'all';

  // 若由外部指定聚焦搜索框，打开后立即聚焦
  const lastFocusSeq = useRef<number>(getSwitcherFocusSeq());
  useEffect(() => {
    const seq: number = getSwitcherFocusSeq();
    if (seq !== lastFocusSeq.current) {
      lastFocusSeq.current = seq;
      window.requestAnimationFrame(() => searchInputRef.current?.focus());
    }
  }, []);

  const currentTab: WorkTab | null = parseWorkRoute(loc.pathname);
  const activeId: string = currentTab ? tabId(currentTab) : '';
  const activeTopicKey: string = currentTab?.type === 'topic' ? currentTab.key : '';

  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of snap?.topics ?? []) m.set(t.key, t);
    return m;
  }, [snap?.topics]);

  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of snap?.projects ?? []) m.set(p.key, p);
    return m;
  }, [snap?.projects]);

  const activeProjectKey: string = useMemo(() => {
    if (currentTab?.type === 'project') return currentTab.key;
    if (currentTab?.type === 'topic') return topicMap.get(currentTab.key)?.project_key ?? '';
    return '';
  }, [currentTab, topicMap]);

  // 专项与群聊的展开态（默认仅当前所在专项展开，展开动作同步记住）
  const [expandedProj, setExpandedProj] = useState<Record<string, boolean>>(() =>
    (activeProjectKey ? { [activeProjectKey]: true } : {}),
  );
  const [extraByGroup, setExtraByGroup] = useState<Record<string, number>>({});
  const [showOldProjects, setShowOldProjects] = useState<boolean>(false);
  const [expandedChats, setExpandedChats] = useState<Record<string, boolean>>({});

  const toggleProject = (key: string): void => {
    setExpandedProj((cur) => {
      const next: boolean = !cur[key];
      setPref(`grp.${key}`, next ? '1' : '0');
      return { ...cur, [key]: next };
    });
  };

  const toggleChat = (key: string): void => {
    setExpandedChats((cur) => {
      const next: boolean = !cur[key];
      setPref(`grp.c.${key}`, next ? '1' : '0');
      return { ...cur, [key]: next };
    });
  };

  const bumpExtra = (id: string, nextExtra: number): void => {
    setExtraByGroup((cur) => ({ ...cur, [id]: nextExtra }));
  };

  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const asksData = useMemo(() => (snap ? asks(snap, now, tidy) : null), [snap, now, tidy]);
  const stoppedKeys: Set<string> = useMemo(() => (asksData ? stoppedSet(asksData) : new Set<string>()), [asksData]);
  const stoppedSeen = useStoppedSeenMap();
  const retiredStoppedKeys: Set<string> = useMemo(() => {
    if (!snap) return new Set<string>();
    const allNormal = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
    return resolveRetiredStoppedKeys(allNormal, stoppedKeys, stoppedSeen, { qKeys, live: snapLive });
  }, [snap, stoppedKeys, stoppedSeen, qKeys, snapLive]);
  const alertStoppedKeys: Set<string> = useMemo(
    () => activeStoppedKeys(stoppedKeys, retiredStoppedKeys),
    [stoppedKeys, retiredStoppedKeys],
  );
  useEffect(() => {
    if (!activeTopicKey || !stoppedKeys.has(activeTopicKey)) return;
    const hit = topicMap.get(activeTopicKey);
    if (hit) markStoppedTopicSeen(hit.key, stoppedFailureSig(hit));
  }, [activeTopicKey, stoppedKeys, topicMap]);

  const docCacheVer: number = useDocCacheVersion();

  // 区 1：最近打开（最新在左）
  const recentItems = useMemo(() => {
    if (!snap) return [];
    const out: { tab: WorkTab; id: string; to: string; label: string; number?: number; avatar?: string; isActivity?: boolean; isDoc?: boolean }[] = [];
    for (const tab of [...workTabs].reverse()) {
      const id = tabId(tab);
      if (tab.type === 'activity') {
        out.push({ tab, id, to: '/activity', label: '全部动态', isActivity: true });
      } else if (tab.type === 'butler') {
        if (!snap.butler_key) continue;
        out.push({ tab, id, to: '/butler', label: '管家', avatar: 'butler' });
      } else if (tab.type === 'project') {
        const p = projectMap.get(tab.key);
        if (!p) continue;
        out.push({ tab, id, to: tabPath(tab), label: p.title, avatar: p.avatar });
      } else if (tab.type === 'doc') {
        const parsed = parseDocKey(tab.key);
        if (!parsed) continue;
        const artMeta = parsed.docKind === 'artifact' ? getArtifactMeta(tab.key) : undefined;
        const cnvMeta = parsed.docKind === 'canvas' ? getCanvasMeta(tab.key) : undefined;
        const dm = resolveDocDisplayMeta(tab.key, snap, { docTitleOverride: artMeta?.name || cnvMeta?.caption || tab.title, docUrlOverride: artMeta?.link });
        out.push({ tab, id, to: tabPath(tab), label: dm.shortTitle || dm.title, isDoc: true });
      } else if (tab.type === 'app') {
        continue;
      } else {
        const t = topicMap.get(tab.key);
        if (!t) continue;
        out.push({ tab, id, to: tabPath(tab), label: t.title || '未命名话题', number: t.number });
      }
    }
    return out;
  }, [snap, workTabs, projectMap, topicMap, docCacheVer]);

  // 区 2：要你处理 N（排除已看过或已接管退场的失败话题，缓解红点疲劳）
  const askRows: AskRowItem[] = useMemo(
    () => (snap && asksData ? buildAskRows(snap, asksData, snapLive, retiredStoppedKeys) : []),
    [snap, asksData, snapLive, retiredStoppedKeys],
  );

  // 区 3 & 4：专项树、管家、群聊与独立话题（复用 sideGroupTopics.ts + sidePrefs.ts）
  const tree = useMemo(() => {
    if (!snap) {
      return {
        liveProjects: [] as SwitcherProjectGroup[],
        oldProjects: [] as SwitcherProjectGroup[],
        chats: [] as SideGroup[],
        looseMain: [] as SnapshotTopic[],
        butlerLiveCount: 0,
        butlerWaitCount: 0,
      };
    }
    const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
    const projIds = new Set<string>(snap.projects.map((p: SnapshotProject) => p.key));
    const viewOpts = { qKeys, stoppedKeys: alertStoppedKeys, now, live: snapLive };
    const projGroups: SwitcherProjectGroup[] = snap.projects.map((p: SnapshotProject) => {
      const own: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.project_key === p.key);
      const lead: SnapshotTopic | undefined = leadOf(snap, p);
      const baseCounts = projectGroupCounts(own, lead, stoppedKeys, qKeys, snapLive);
      const counts = retireProjectGroupCounts(baseCounts, own, retiredStoppedKeys, qKeys, snapLive);
      const last: number = Math.max(p.updated_at || 0, lead?.updated_at || 0, ...own.map((t: SnapshotTopic) => t.updated_at || 0));
      const steady: number = selectProjectSteadyAt(p, lead, own, viewOpts);
      const closed: boolean = p.status === '做完' || p.status === '已取消';
      const quiet: boolean = !counts.waiting && !counts.stopped && !counts.stuck && !counts.running && !isHalted(p)
        && (closed || now - last > 3 * 86400);
      return { p, topics: own, lead, ...counts, quiet, steady, last };
    });

    const rankOf = (g: SwitcherProjectGroup): number => (
      g.waiting + g.stopped + g.stuck > 0 || isHalted(g.p) ? 0 : g.running > 0 ? 1 : 2
    );
    const liveRaw: SwitcherProjectGroup[] = projGroups
      .filter((g: SwitcherProjectGroup) => !g.quiet)
      .sort((a: SwitcherProjectGroup, b: SwitcherProjectGroup) =>
        rankOf(a) - rankOf(b) || b.steady - a.steady || a.p.key.localeCompare(b.p.key),
      );
    const liveProjects: SwitcherProjectGroup[] = applySavedOrder(
      liveRaw,
      (g: SwitcherProjectGroup) => g.p.key,
      sideOrder.projects,
      { newFirst: true },
    );
    const oldProjects: SwitcherProjectGroup[] = projGroups
      .filter((g: SwitcherProjectGroup) => g.quiet)
      .sort((a: SwitcherProjectGroup, b: SwitcherProjectGroup) => b.last - a.last || a.p.key.localeCompare(b.p.key));

    const chats: SideGroup[] = sideGroups(
      topics,
      (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).waiting,
      (t: SnapshotTopic) => alertStoppedKeys.has(t.key),
      (t: SnapshotTopic) => selectTopicView(t, { qKeys, live: snapLive }).doing,
      (t: SnapshotTopic) => selectTopicSteadyAt(t, viewOpts),
    );
    const loose: SnapshotTopic[] = topics.filter(
      (t: SnapshotTopic) => (!t.project_key || !projIds.has(t.project_key)) && !t.chat,
    );
    const looseMain: SnapshotTopic[] = loose.filter(
      (t: SnapshotTopic) => isLiveTopic(t, alertStoppedKeys, qKeys, snapLive, retiredStoppedKeys) || Boolean(t.number),
    );
    const butlerTopic: SnapshotTopic | undefined = snap.butler_key ? topicMap.get(snap.butler_key) : undefined;
    const butlerRole = leadActivity(butlerTopic, qKeys, snapLive);
    let butlerWait = butlerRole.waiting ? 1 : 0;
    let butlerLive = butlerRole.live ? 1 : 0;
    for (const t of looseMain) {
      if (isLiveTopic(t, alertStoppedKeys, qKeys, snapLive, retiredStoppedKeys)) butlerLive += 1;
      const v = selectTopicView(t, { qKeys, live: snapLive });
      if (v.tone === 'waiting' || alertStoppedKeys.has(t.key) || v.tone === 'stuck') butlerWait += 1;
    }

    return { liveProjects, oldProjects, chats, looseMain, butlerLiveCount: butlerLive, butlerWaitCount: butlerWait };
  }, [snap, stoppedKeys, alertStoppedKeys, retiredStoppedKeys, qKeys, snapLive, now, sideOrder.projects, topicMap]);

  const sortCtx = useMemo(
    () => ({ qKeys, stoppedKeys: alertStoppedKeys, retiredStoppedKeys, now, live: snapLive }),
    [qKeys, alertStoppedKeys, retiredStoppedKeys, now, snapLive],
  );
  const butlerLp = useLongPress({ kind: 'butler' });

  const renderOrderedTopics = (
    groupId: string,
    raw: readonly SnapshotTopic[],
    bucketOrder?: readonly string[],
  ): React.ReactNode => {
    const hotKeys = new Set<string>();
    const hotList: SnapshotTopic[] = [];
    const calmList: SnapshotTopic[] = [];
    for (const t of raw) {
      if (isLiveTopic(t, alertStoppedKeys, qKeys, snapLive, retiredStoppedKeys)) {
        hotKeys.add(t.key);
        hotList.push(t);
      } else {
        calmList.push(t);
      }
    }
    const orderedHot = sortHotTopics(hotList, qKeys, alertStoppedKeys);
    const orderedCalm = topicSort === 'status'
      ? applySavedOrder([...calmList].sort(byRecent), (t: SnapshotTopic) => t.key, bucketOrder ?? [], { newFirst: true })
      : sortSideTopics(calmList, topicSort, sortCtx);
    const ordered: SnapshotTopic[] = topicSort === 'status'
      ? [...orderedHot, ...orderedCalm]
      : sortSideTopics(raw, topicSort, sortCtx);
    const sel = selectGroupTopics({
      ordered,
      hotKeys,
      activeKey: activeTopicKey,
      extraShown: extraByGroup[groupId] ?? 0,
      activeOnly: false,
      expandStep: GROUP_EXPAND_STEP,
    });
    return (
      <>
        {sel.shown.map((t: SnapshotTopic) => (
          <SwitcherTopicRow
            key={t.key}
            t={t}
            activeKey={activeTopicKey}
            stoppedKeys={stoppedKeys}
            retiredStoppedKeys={retiredStoppedKeys}
            qKeys={qKeys}
            snapLive={snapLive}
            calm={!hotKeys.has(t.key)}
          />
        ))}
        {sel.hiddenCount > 0 ? (
          <button
            type="button"
            className="sw-more-btn"
            data-testid="switcher-group-more"
            onClick={() => bumpExtra(groupId, sel.nextExtra)}
          >
            <span>更早的 {sel.hiddenCount} 个</span>
            <span>+{sel.nextStepCount}</span>
          </button>
        ) : null}
      </>
    );
  };

  const renderProjectRow = (g: SwitcherProjectGroup): React.ReactNode => {
    const isCurrentProj: boolean = currentTab?.type === 'project' && currentTab.key === g.p.key;
    const isOpen: boolean = Boolean(expandedProj[g.p.key]);
    const pFlags = projectActionFlags(g.p, caps);
    return (
      <SwitcherProjectRow
        key={g.p.key}
        g={g}
        isCurrentProj={isCurrentProj}
        isOpen={isOpen}
        canNewTopic={pFlags.newTopic}
        onToggle={() => toggleProject(g.p.key)}
      >
        {isOpen && g.topics.length > 0 ? (
          <div className="sw-sub">
            {renderOrderedTopics(`p:${g.p.key}`, g.topics, sideOrder.topics[g.p.key])}
          </div>
        ) : null}
      </SwitcherProjectRow>
    );
  };

  const hasSettingsDot: boolean = pending.total > 0 || Boolean(upMark);
  const onBoard: boolean = loc.pathname === '/';
  const onSettings: boolean = loc.pathname === '/settings' || loc.pathname.startsWith('/settings/');
  const onButler: boolean = loc.pathname === '/butler';

  return (
    <>
      {searching && (qs.hasButler || qs.projects.length > 0) ? (
        <div className="sw-scopes" role="group" aria-label="负责人范围筛选" data-testid="switcher-scopes">
          <HScroll label="负责人范围筛选">
            <div className="sw-scopes-row">
              {qs.scopeOptions.length > 0 ? qs.scopeOptions.map((opt: ScopeChipOption) => {
                const on: boolean = qs.scope === opt.scope;
                return (
                  <button
                    key={opt.scope}
                    type="button"
                    className={`sw-scope-btn${on ? ' on' : ''}`}
                    aria-pressed={on}
                    onClick={() => qs.pickScope(opt.scope, searchInputRef.current)}
                  >
                    {opt.avatar ? <RoleAvatar name={opt.avatar} size={14} /> : null}
                    <span>{opt.label}</span>
                  </button>
                );
              }) : (
                <span className="sw-empty-hint">没有匹配的负责人 “@{qs.parsed.prefix}”</span>
              )}
            </div>
          </HScroll>
        </div>
      ) : null}

      <div className="sw-scroll-wrap">
        <div className="sw-scroll" data-testid="switcher-scroll">
          {searching ? (
            <div data-testid="switcher-search-results">
              {qs.sections.map((sec) => (
                <div key={sec.key} className="sw-sec">
                  {sec.label ? (
                    <div className="sw-sec-h">
                      <span>{sec.label}</span>
                      {sec.hint ? <span className="sw-sec-cnt">{sec.hint}</span> : null}
                    </div>
                  ) : null}
                  {sec.items.map((it: QuickItem) => (
                    <Link
                      key={it.id}
                      to={it.to}
                      className="sw-qrow"
                      data-testid={`switcher-q-${it.kind}`}
                      onClick={closeSwitcher}
                    >
                      <span className="sw-qrow-ic">
                        {it.number ? <TopicBadge number={it.number} /> : QS_ICONS[it.kind]}
                      </span>
                      <span className="sw-qrow-tx">
                        <span className="sw-qrow-t"><Marked text={it.title} terms={qs.terms} /></span>
                        {it.sub ? <span className="sw-qrow-s"><Marked text={it.sub} terms={qs.terms} /></span> : null}
                      </span>
                      {it.meta ? <span className="sw-tag muted">{it.meta}</span> : null}
                    </Link>
                  ))}
                </div>
              ))}
              {qs.waiting ? (
                <p className="sw-empty"><Clock size={14} style={{ display: 'inline', verticalAlign: '-2px', marginRight: 4 }} />在搜对话与归档…</p>
              ) : qs.effectiveQ && !qs.items.some((x: QuickItem) => x.kind !== 'all') ? (
                <p className="sw-empty">没有找到匹配项，试试换个关键词。</p>
              ) : null}
            </div>
          ) : (
            <>
              {/* 区 1：最近打开 */}
              {recentItems.length > 0 ? (
                <section className="sw-sec" aria-label="最近打开" data-testid="switcher-recent">
                  <div className="sw-sec-h">
                    <span>最近打开</span>
                    <span className="sw-sec-cnt">{recentItems.length}</span>
                  </div>
                  <HScroll className="sw-recent" label="最近打开">
                    <div className="sw-recent-row">
                      {recentItems.map((item) => (
                        <Link
                          key={item.id}
                          to={item.to}
                          className={`sw-chip${item.id === activeId ? ' on' : ''}`}
                          data-testid="switcher-recent-item"
                          onClick={closeSwitcher}
                        >
                          <span className="sw-chip-in">
                            {item.isActivity ? <Activity size={15} aria-hidden="true" /> : null}
                            {item.isDoc ? <FileText size={15} aria-hidden="true" /> : null}
                            {item.avatar ? <RoleAvatar name={item.avatar} size={18} /> : null}
                            {item.number ? <TopicBadge number={item.number} /> : null}
                            <span className="sw-chip-t">{item.label}</span>
                          </span>
                        </Link>
                      ))}
                    </div>
                  </HScroll>
                </section>
              ) : null}

              {/* 区 2：要你处理 N */}
              {askRows.length > 0 ? (
                <section className="sw-sec" aria-label="要你处理" data-testid="switcher-asks">
                  <div className="sw-sec-h">
                    <span>要你处理</span>
                    <span className="sw-sec-cnt warn">{askRows.length}</span>
                  </div>
                  {askRows.map((row: AskRowItem, idx: number) => (
                    <SwitcherAskRow key={row.id} row={row} first={idx === 0} />
                  ))}
                </section>
              ) : null}

              {/* 区 3：专项与管家 */}
              <section className="sw-sec" aria-label="专项与管家" data-testid="switcher-projects">
                <div className="sw-sec-h">
                  <span>专项与管家</span>
                  <span className="sw-sec-cnt">{tree.liveProjects.length} 活跃</span>
                </div>
                {snap?.butler_key ? (
                  <div className="sw-grp-line" data-testid="switcher-butler-row">
                    <Link
                      to="/butler"
                      className={`sw-grp-link${onButler ? ' on' : ''}`}
                      onClick={closeSwitcher}
                      {...butlerLp}
                    >
                      <RoleAvatar name="butler" size={22} />
                      <span className="sw-row-t">管家</span>
                      {tree.butlerWaitCount > 0 ? (
                        <span className="sw-grp-meta warn">{tree.butlerWaitCount} 等你</span>
                      ) : tree.butlerLiveCount > 0 ? (
                        <span className="sw-grp-meta">{tree.butlerLiveCount} 活跃</span>
                      ) : null}
                    </Link>
                    {caps.canLaunch ? (
                      <Link
                        to="/new"
                        className="sw-grp-btn"
                        aria-label="在管家下新建话题"
                        data-testid="switcher-butler-new"
                        onClick={closeSwitcher}
                      >
                        <Plus aria-hidden="true" />
                      </Link>
                    ) : null}
                  </div>
                ) : null}
                {tree.liveProjects.map(renderProjectRow)}
                {tree.oldProjects.length > 0 ? (
                  <>
                    <button
                      type="button"
                      className="sw-more-btn"
                      aria-expanded={showOldProjects}
                      data-testid="switcher-old-projects"
                      onClick={() => setShowOldProjects(!showOldProjects)}
                    >
                      <span>{showOldProjects ? '收起更早的专项' : `更早的专项 ${tree.oldProjects.length} 个`}</span>
                      <ChevronRight size={15} style={{ transform: showOldProjects ? 'rotate(90deg)' : undefined }} />
                    </button>
                    {showOldProjects ? tree.oldProjects.map(renderProjectRow) : null}
                  </>
                ) : null}
              </section>

              {/* 区 4：群聊与独立话题 */}
              {tree.chats.length > 0 || tree.looseMain.length > 0 ? (
                <section className="sw-sec" aria-label="群聊与独立话题" data-testid="switcher-chats-loose">
                  <div className="sw-sec-h">
                    <span>群聊与独立话题</span>
                    <Link to="/topics" className="sw-sec-link" onClick={closeSwitcher}>
                      全部话题 ›
                    </Link>
                  </div>
                  {tree.chats.map((g: SideGroup) => {
                    const isOpen: boolean = Boolean(expandedChats[g.key]);
                    const urgent: number = g.waiting + g.stopped;
                    return (
                      <div key={g.key}>
                        <div className="sw-grp-line">
                          <Link
                            to={`/topics?group=${encodeURIComponent(g.key)}`}
                            className="sw-grp-link"
                            onClick={closeSwitcher}
                          >
                            <span className="sw-hash" aria-hidden="true">#</span>
                            <span className="sw-row-t">{g.name}</span>
                            <span className={`sw-grp-meta${urgent > 0 ? ' warn' : ''}`}>
                              {urgent > 0 ? `${urgent} 待处理` : `${g.topics.length}`}
                            </span>
                          </Link>
                          <button
                            type="button"
                            className={`sw-grp-btn${isOpen ? ' open' : ''}`}
                            aria-label={isOpen ? `收起群「${g.name}」` : `展开群「${g.name}」`}
                            aria-expanded={isOpen}
                            onClick={() => toggleChat(g.key)}
                          >
                            <ChevronRight className="sw-chev" aria-hidden="true" />
                          </button>
                        </div>
                        {isOpen ? (
                          <div className="sw-sub">
                            {renderOrderedTopics(`c:${g.key}`, [...g.topics].sort(byNumberDesc))}
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                  {tree.looseMain.length > 0 ? renderOrderedTopics('loose', tree.looseMain) : null}
                </section>
              ) : null}
            </>
          )}
        </div>
      </div>

      {/* 区 5：吸底 60px 拇指区固定栏（左 16px 搜索框 + 右「看板」「设置」无框按钮，无 Esc 键帽） */}
      <div className={`sw-foot${searching ? ' is-searching' : ''}`} data-testid="switcher-foot">
        <label className="sw-search">
          <Search aria-hidden="true" />
          {qs.activeScopeOpt ? (
            <span className="sw-search-chip" data-testid="switcher-scope-chip">
              {qs.activeScopeOpt.label}
            </span>
          ) : null}
          <input
            ref={searchInputRef}
            type="search"
            enterKeyHint="search"
            value={qs.q}
            placeholder={qs.activeScopeOpt ? `在「${qs.activeScopeOpt.label}」下搜索…` : '搜专项、话题或 @负责人…'}
            aria-label="搜专项、话题或 @负责人"
            data-testid="switcher-search-input"
            onCompositionStart={() => { composing.current = true; }}
            onCompositionEnd={(e: React.CompositionEvent<HTMLInputElement>) => {
              composing.current = false;
              qs.handleInputChange(e.currentTarget.value, false);
            }}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => qs.handleInputChange(e.target.value, composing.current)}
            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
              if (e.nativeEvent.isComposing || composing.current || e.keyCode === 229) return;
              if (e.key === 'Backspace' && !qs.q && qs.scope !== 'all') {
                e.preventDefault();
                qs.setScope('all');
                return;
              }
              if (e.key === 'Enter') {
                e.preventDefault();
                if (qs.parsed.prefix !== null) {
                  const cand = qs.scopeOptions.find((o: ScopeChipOption) => o.scope !== 'all');
                  if (cand) qs.pickScope(cand.scope, searchInputRef.current);
                  return;
                }
                const first: QuickItem | undefined = qs.items[0];
                if (first) {
                  closeSwitcher();
                  void nav(first.to);
                } else if (qs.effectiveQ) {
                  closeSwitcher();
                  void nav(`/search?q=${encodeURIComponent(qs.effectiveQ)}`);
                }
              }
            }}
          />
          {searching ? (
            <button
              type="button"
              className="sw-search-clr"
              aria-label="清空搜索"
              data-testid="switcher-search-clear"
              onClick={(e: React.MouseEvent) => {
                e.preventDefault();
                qs.reset();
                searchInputRef.current?.focus();
              }}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </label>
        <Link
          to="/"
          className={`sw-nav-btn${onBoard ? ' on' : ''}`}
          data-testid="switcher-nav-board"
          onClick={closeSwitcher}
        >
          <LayoutDashboard aria-hidden="true" />
          <span>看板</span>
        </Link>
        <Link
          to="/settings"
          className={`sw-nav-btn${onSettings ? ' on' : ''}`}
          data-testid="switcher-nav-settings"
          onClick={closeSwitcher}
        >
          <Settings aria-hidden="true" />
          <span>设置</span>
          {hasSettingsDot ? <i className="sw-nav-dot" aria-label={upMark || '有待审核项'} data-testid="switcher-settings-dot" /> : null}
        </Link>
      </div>
    </>
  );
};

export const SwitcherSheet: React.FC = () => {
  const open: boolean = useSwitcherOpen();
  const loc = useLocation();
  const prevPath = useRef<string>(loc.pathname + loc.search);
  useEffect(() => {
    const cur = loc.pathname + loc.search;
    if (cur !== prevPath.current) {
      prevPath.current = cur;
      closeSwitcher();
    }
  }, [loc.pathname, loc.search]);

  return (
    <Sheet open={open} onClose={closeSwitcher} className="sw-sheet" scrimClassName="sw-scrim">
      <SwitcherBody />
    </Sheet>
  );
};
