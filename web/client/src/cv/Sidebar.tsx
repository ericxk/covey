/** 电脑的侧栏（从 Shell.tsx 搬出来，T1171）：新话题、大厅、看板、周期任务、设置几个入口，专项分组和话题行、搜索、同步点，以及收起的窄条。 */
import React, { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { CalendarClock, ChevronRight, Gauge, LayoutDashboard, PanelLeft, Pencil, Pin, Plus, Search, Settings, X } from 'lucide-react';
import type { DiscussionsData, DiscussionSummary, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { hoverPrefetch, hoverProject, useDiscussions, useSettings, useSnapshot, useTidy, useQuota, useSchedules } from '@client/src/hooks/use-workbench';
import { intentProps, useNavOn } from '@client/src/lib/navIntent';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { ageMs, shortWhen } from './format';
import { byNumberDesc, byRecent, isRunning, isWaiting, pref, setPref, steadyAt, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { setCollapsed, useCollapsed } from './store';
import { ThemeToggle } from './ThemeToggle';
import { listTone } from './topicText';
import brandMark from './brand/covey.svg';
import { askCounts, asks, askSum, haltWords, isHalted, stoppedSet, type Asks } from './projectData';
import { PaneHandle } from './PaneHandle';
import { TidyButton } from './Tidy';
import { useHeld } from './sideHold';
import { useFlip } from './flip';
import { SIDE_PANE } from './panes';
import { capsuleOf } from './quota';
import { schedulesOn } from './schedules';
import { canDo } from './webOps';
import { PinButton, useCanPin, usePinIntents, usePinTopic } from './PinBits';
import { SideMenu, onRowMenu, startRename, stopRename, useRenaming, useSideMenuOn } from './SideMenu';
import { RenameInput, useCanRename, useRenameIntents } from './TitleEdit';
import {
  applySavedOrder,
  reorderKeys,
  savePinOrder,
  saveProjectOrder,
  saveTopicOrder,
  useSideOrder,
  type DropEdge,
  type SideDragItem,
} from './sidePrefs';
import { withRenameIntents, type RenameIntent } from '@client/src/data/topicRename';
import { isPinned, pinnedTopics, pinsShown, withPinIntents, type PinIntent } from '@client/src/data/topicPins';
import { settingsTo } from './pathsDevices';
import { HallIcon, useHere, usePending, pendingWords, useUpgradeMark, onBoard, onHall } from './shellNav';
import { byMember, groupCount, groupTo, sideGroups, starterWords, type SideGroup } from './groups';
import { useIsWide } from '@client/src/hooks/use-breakpoint';
import { hasOwnName, isStanding, leadLabel } from './leadProfile';
import { NewLeadDialog } from './LeadProfileDialog';
import { DiscussionDialog, FaceRow } from './DiscussionBits';
import { discussionsOn, discussionTo, previewOf, stateOf } from './discussionView';

type SideFilter = 'all' | 'waiting' | 'stopped' | 'result' | 'running';

type TopicZoneInfo = {
  zone: 'pinned' | 'project' | 'loose';
  projectKey?: string;
  keys: readonly string[];
  draggable: boolean;
};

type SideDropTarget = {
  kind: 'project' | 'topic' | 'pinzone';
  key: string;
  zone?: 'pinned' | 'project' | 'loose';
  edge?: DropEdge;
};

interface SideDragContextValue {
  item: SideDragItem | null;
  topic: SnapshotTopic | null;
  over: SideDropTarget | null;
  begin: (item: SideDragItem, topic?: SnapshotTopic | null) => void;
  hover: (target: SideDropTarget | null) => void;
  end: () => void;
  dropOnProject: (targetKey: string, edge: DropEdge) => void;
  dropOnTopic: (targetTopic: SnapshotTopic, targetZone: TopicZoneInfo, edge: DropEdge) => void;
  dropOnPinZone: () => void;
}

const SideDragCtx = createContext<SideDragContextValue | null>(null);
const TopicZoneCtx = createContext<TopicZoneInfo | null>(null);

const calcEdge = (e: React.DragEvent): DropEdge => {
  const r: DOMRect = e.currentTarget.getBoundingClientRect();
  return e.clientY < r.top + r.height / 2 ? 'before' : 'after';
};

/** 侧栏话题行右下角画状态点的状态：要你处理、告诉你一声和在做的；做完、空闲、排队、已停止不画（灰点不带信息） */
const LOUD: ReadonlySet<ToneKey> = new Set<ToneKey>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 话题的头像（T645，和飞书私聊区、大厅一样）：自己颜色上的 T 号；状态是右下角一个点，同专项头像上负责人的状态点 */
const TopicLogo: React.FC<{ n: number | null; tone: ToneKey }> = ({ n, tone }) => (
  <span className="a-tlogo">
    <TopicBadge number={n} />
    {LOUD.has(tone) ? <Dot tone={tone} /> : null}
  </span>
);

/** 和话题头像一样宽的空位：「其余 N 个话题」「还有 N 个」的字和上面的标题对齐 */
const LogoSpace: React.FC = () => <span className="a-tlogo a-tspace" aria-hidden="true"><span className="a-tbadge" /></span>;

const onNew = (p: string): boolean => p === '/new';

const onSchedules = (p: string): boolean => p === '/schedules';

const onSettingsPage = (p: string): boolean => p.startsWith('/settings');

/* 侧栏的一级导航（新话题、大厅、看板、周期任务、设置） */
const SideNew: React.FC<{ mini: boolean }> = ({ mini }) => {
  const on: boolean = useHere(onNew);
  return (
    <Link to="/new" className={`row a-nav ${on ? 'on' : ''}`} title="新话题" {...intentProps('/new')}>
      <Plus className="ic" />
      {mini ? null : <span className="t">新话题</span>}
    </Link>
  );
};

const SideHall: React.FC<{ mini: boolean }> = ({ mini }) => {
  const on: boolean = useHere(onHall);
  return (
    <Link to="/butler" className={`row a-nav ${on ? 'on' : ''}`} title="大厅" {...intentProps('/butler')}>
      <HallIcon className="ic" />
      {mini ? null : <span className="t">大厅</span>}
    </Link>
  );
};

const SideBoard: React.FC<{ mini: boolean; act: number; running: number }> = ({ mini, act, running }) => {
  const on: boolean = useHere(onBoard);
  return (
    <Link to="/" className={`row a-nav ${on ? 'on' : ''}`} title="看板" {...intentProps('/')}>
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

const SideSchedules: React.FC<{ mini: boolean }> = ({ mini }) => {
  const on: boolean = useHere(onSchedules);
  return (
    <Link to="/schedules" className={`row a-nav ${on ? 'on' : ''}`} title="周期任务：按设定时间自动触发" data-testid="nav-schedules" {...intentProps('/schedules')}>
      <CalendarClock className="ic" />
      {mini ? null : <span className="t">周期任务</span>}
    </Link>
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
/** pin：行尾悬停（或键盘停到）露出图钉，置顶、取消置顶（v59，PinBits.tsx）；bright：置顶区里的行，静着、做完的也不发灰（长期话题静着是常态） */
const TopicRow = React.memo(function TopicRow({ t, active: here, stopped, mini, pin, bright, now }: {
  t: SnapshotTopic; active: boolean; stopped?: boolean; mini?: boolean; pin?: boolean; bright?: boolean; now?: number;
}) {
  const qc = useQueryClient();
  const tn: ToneKey = stopped ? 'stopped' : listTone(t);
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const to: string = `/topics/${encodeURIComponent(t.key)}`;
  // 按下就亮（lib/navIntent.ts）：不等话题页画完
  const active: boolean = useNavOn((p: string) => p === to, here ? to : '');
  // 右键菜单（SideMenu.tsx）：改名就在这一行改，置顶、新标签页、复制链接
  const menuOn: boolean = useSideMenuOn() && !mini && t.kind === 'topic';
  const canRename: boolean = useCanRename() && !mini && t.kind === 'topic';
  const zoneInfo: TopicZoneInfo | null = useContext(TopicZoneCtx);
  const drag: SideDragContextValue | null = useContext(SideDragCtx);
  const rid: string = React.useId();
  const editing: boolean = useRenaming(rid);
  if (editing && !mini) {
    return (
      <div className="a-tpw a-tp-editing">
        <div className="a-tp on">
          <TopicLogo n={t.number} tone={tn} />
          <RenameInput t={t} onDone={stopRename} />
        </div>
      </div>
    );
  }
  if (mini) {
    return (
      <Link to={to} className={`row ${active ? 'on' : ''}`} title={name} aria-label={name} {...intentProps(to)}>
        <TopicLogo n={t.number} tone={tn} />
      </Link>
    );
  }
  const when: string = t.updated_at ? shortWhen(t.updated_at, now) : '';
  const canDrag: boolean = !!zoneInfo?.draggable && !!drag && t.kind === 'topic';
  const isDragging: boolean = drag?.item?.kind === 'topic' && drag.item.key === t.key && drag.item.zone === zoneInfo?.zone;
  const isOver: boolean = drag?.over?.kind === 'topic' && drag.over.key === t.key && drag.over.zone === zoneInfo?.zone;
  const edgeCls: string = isOver && drag?.over?.edge ? ` drag-${drag.over.edge}` : '';
  const allowDrop = (): boolean => {
    if (!canDrag || !drag?.item || drag.item.kind !== 'topic' || !zoneInfo) return false;
    if (drag.item.key === t.key && drag.item.zone === zoneInfo.zone) return false;
    // 同区拖拽排序；或跨区拖入置顶 / 从置顶拖出取消置顶
    if (drag.item.zone === zoneInfo.zone) {
      return zoneInfo.zone !== 'project' || drag.item.projectKey === zoneInfo.projectKey;
    }
    return zoneInfo.zone === 'pinned' || drag.item.zone === 'pinned';
  };
  const row = (
    <Link
      to={to}
      className={`a-tp${active ? ' on' : ''}${t.unseen ? ' unseen' : ''}${!bright && (tn === 'cancelled' || tn === 'idle') ? ' dim' : ''}`}
      title={canRename ? `${name}（双击改名）` : name}
      aria-label={t.unseen ? `${name}（做完还没看）` : name}
      {...hoverPrefetch(qc, t.key)}
      {...intentProps(to)}
      onContextMenu={menuOn ? (e: React.MouseEvent) => onRowMenu(t, e, rid) : undefined}
      onDoubleClick={canRename ? (e: React.MouseEvent) => { e.preventDefault(); e.stopPropagation(); startRename(rid); } : undefined}
    >
      <TopicLogo n={t.number} tone={tn} />
      <span className="a-tt">{t.title}</span>
      {/* v61：群里同事开的话题，行尾写是谁（用户自己开的不写） */}
      {byMember(t) ? <span className="a-tby">{starterWords(t).replace(/发起$/u, '')}</span> : when ? <span className="a-tmeta">{when}</span> : null}
      {t.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
    </Link>
  );
  const actions: boolean = (pin || canRename) && t.kind === 'topic';
  if (!actions && !canDrag) return row;
  return (
    <div
      className={`a-tpw${isPinned(t) ? ' pinned' : ''}${isDragging ? ' dragging' : ''}${edgeCls}`}
      data-topic-key={t.key}
      draggable={canDrag}
      onDragStart={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', t.key);
        drag.begin({ kind: 'topic', key: t.key, zone: zoneInfo.zone, projectKey: zoneInfo.projectKey }, t);
      } : undefined}
      onDragOver={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        if (!allowDrop()) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        drag.hover({ kind: 'topic', key: t.key, zone: zoneInfo.zone, edge: calcEdge(e) });
      } : undefined}
      onDrop={canDrag && zoneInfo && drag ? (e: React.DragEvent) => {
        if (!allowDrop()) return;
        e.preventDefault();
        e.stopPropagation();
        drag.dropOnTopic(t, zoneInfo, calcEdge(e));
      } : undefined}
      onDragEnd={canDrag && drag ? () => drag.end() : undefined}
    >
      {row}
      {canRename ? (
        <button
          type="button"
          className="a-editb"
          aria-label="改名"
          title="改名（或双击）"
          data-testid="side-rename-btn"
          onClick={(e: React.MouseEvent) => {
            e.preventDefault();
            e.stopPropagation();
            startRename(rid);
          }}
        >
          <Pencil aria-hidden="true" />
        </button>
      ) : null}
      {pin && t.kind === 'topic' ? <PinButton t={t} className="a-pinb" /> : null}
    </div>
  );
});

/** 侧栏最上面的「置顶」（v59，T1173；用户定的：在要你处理上面，一行一条）：按置顶先后，超过 PIN_SHOWN 个时其余折成“其余 N 个置顶”，
 *  展开与否记在这台浏览器上（同“在做”的展开）。没有置顶的话题时整块不画 */
const PinnedGroup: React.FC<{ pins: SnapshotTopic[]; isOn: (t: SnapshotTopic) => boolean; stoppedKeys: ReadonlySet<string> }> = ({ pins, isOn, stoppedKeys }) => {
  const [open, setOpen] = useState<boolean>(() => pref('grp.pinned', '0') === '1');
  const drag: SideDragContextValue | null = useContext(SideDragCtx);
  const n: number = pinsShown(pins.length, open);
  const toggle = (): void => {
    setPref('grp.pinned', open ? '0' : '1');
    setOpen(!open);
  };
  const zoneValue = useMemo<TopicZoneInfo>(() => ({
    zone: 'pinned',
    keys: pins.map((t: SnapshotTopic) => t.key),
    draggable: true,
  }), [pins]);
  const pinZoneOver: boolean = drag?.over?.kind === 'pinzone';
  const canDropPin: boolean = drag?.item?.kind === 'topic' && drag.item.zone !== 'pinned';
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
};

/** 收起的窄条侧栏：先是等你、在做这些（最多 12 个），一条细线，再是其余置顶的话题（置顶区本身最多 10 个，已在上面的不重画） */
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

/** 快照叠上刚改的名字（TitleEdit.tsx）：同 withPins，侧栏冻住时也马上是新名字 */
function withRenames(snap: SnapshotResponse | undefined, intents: ReadonlyMap<string, RenameIntent>): SnapshotResponse | undefined {
  if (!snap || !intents.size) return snap;
  const topics = withRenameIntents(snap.topics, intents, Date.now());
  return topics === snap.topics ? snap : { ...snap, topics: topics as SnapshotTopic[] };
}

/** 快照叠上还作数的置顶点击（PinBits.tsx）：侧栏被鼠标冻住画旧快照时，自己刚点的也马上画出来 */
function withPins(snap: SnapshotResponse | undefined, intents: ReadonlyMap<string, PinIntent>): SnapshotResponse | undefined {
  if (!snap || !intents.size) return snap;
  const topics = withPinIntents(snap.topics, intents, Date.now());
  return topics === snap.topics ? snap : { ...snap, topics: topics as SnapshotTopic[] };
}

interface SideProject {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  waiting: number;
  stopped: number;
  running: number;
  last: number;
  /** 排先后用的最近活动（steadyAt：在跑的话题不算），last 里在跑的话题每次同步都变 */
  steady: number;
}

/** 组里先列要紧的（等你、停住、在做），再补最近的，默认展示最多 6 条，满足 4–5 个活跃专项 × 3–6 个子话题的直达切换 */
const SHOW_IN_GROUP = 6;

const ProjectGroup: React.FC<{
  x: SideProject;
  snap: SnapshotResponse;
  stoppedKeys: ReadonlySet<string>;
  now: number;
  filtering?: boolean;
  filteredTopics?: SnapshotTopic[];
  topicOrder?: readonly string[];
  draggableProject?: boolean;
}> = ({ x, snap, stoppedKeys, now, filtering = false, filteredTopics, topicOrder, draggableProject = false }) => {
  const loc = useLocation();
  const qc = useQueryClient();
  const drag: SideDragContextValue | null = useContext(SideDragCtx);
  const { p } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const canPin: boolean = useCanPin();
  const sourceTopics: SnapshotTopic[] = filteredTopics ?? x.topics;
  const activeTopic: SnapshotTopic | undefined = sourceTopics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
  const onProject: boolean = loc.pathname === base || loc.pathname.startsWith(`${base}/`);
  // 有等你、停住或在做的话题（或专项自己被护栏停住）时默认展开；手动收起过的照手动的
  const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.running > 0 || isHalted(p);
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref(`grp.${p.key}`, '');
    return saved ? saved === '1' : attention;
  });
  const [all, setAll] = useState<boolean>(false);
  const here: string = onProject ? base : activeTopic ? activeTopic.key : '';
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = filtering ? true : open;
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  const naturalOrdered: SnapshotTopic[] = [...sourceTopics.filter(hot).sort(byNumberDesc), ...sourceTopics.filter((t: SnapshotTopic) => !hot(t))];
  const ordered: SnapshotTopic[] = filtering ? naturalOrdered : applySavedOrder(naturalOrdered, (t: SnapshotTopic) => t.key, topicOrder);
  const n: number = filtering ? ordered.length : Math.max(SHOW_IN_GROUP, sourceTopics.filter(hot).length);
  let list: SnapshotTopic[] = all || filtering ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const lead: SnapshotTopic | undefined = snap.topics.find((t: SnapshotTopic) => t.key === p.lead_topic_key);
  const halted: boolean = isHalted(p);
  const cnt: React.ReactNode = x.waiting || x.stopped || halted
    ? <em className={`a-cnt wait${halted ? ' halt' : ''}`} title={`${x.waiting} 等你 · ${x.stopped + (halted ? 1 : 0)} 停住了${halted ? `（专项${haltWords(p)}）` : ''}`}>{x.waiting + x.stopped + (halted ? 1 : 0)}</em>
    : x.running ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em> : null;
  const toggle = (): void => {
    setPref(`grp.${p.key}`, show ? '0' : '1');
    setOpen(!show);
  };
  const leadBusy: boolean = !!lead && (isRunning(lead) || isWaiting(lead));
  const name: string = leadLabel(p);
  const named: boolean = hasOwnName(p) && name !== p.title;
  const standing: boolean = isStanding(p);
  const zoneValue = useMemo<TopicZoneInfo>(() => ({
    zone: 'project',
    projectKey: p.key,
    keys: ordered.map((t: SnapshotTopic) => t.key),
    draggable: !filtering,
  }), [p.key, ordered, filtering]);
  const projDragging: boolean = drag?.item?.kind === 'project' && drag.item.key === p.key;
  const projOver: boolean = drag?.over?.kind === 'project' && drag.over.key === p.key;
  const projEdgeCls: string = projOver && drag?.over?.edge ? ` drag-${drag.over.edge}` : '';
  const canDragProj: boolean = draggableProject && !filtering && !!drag;
  return (
    <div className={`a-grp${show ? ' open' : ''}${projDragging ? ' dragging' : ''}${projEdgeCls}`} data-project-key={p.key}>
      <div
        className={`a-grph${onProject ? ' on' : ''}`}
        draggable={canDragProj}
        onDragStart={canDragProj && drag ? (e: React.DragEvent) => {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', p.key);
          drag.begin({ kind: 'project', key: p.key });
        } : undefined}
        onDragOver={canDragProj && drag ? (e: React.DragEvent) => {
          if (drag.item?.kind !== 'project' || drag.item.key === p.key) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = 'move';
          drag.hover({ kind: 'project', key: p.key, edge: calcEdge(e) });
        } : undefined}
        onDrop={canDragProj && drag ? (e: React.DragEvent) => {
          if (drag.item?.kind !== 'project' || drag.item.key === p.key) return;
          e.preventDefault();
          e.stopPropagation();
          drag.dropOnProject(p.key, calcEdge(e));
        } : undefined}
        onDragEnd={canDragProj && drag ? () => drag.end() : undefined}
      >
        <button type="button" className="a-chev" aria-label={show ? `收起 ${p.title}` : `展开 ${p.title}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link to={base} className={`a-gname${onProject ? ' on' : ''}${named ? ' named' : ''}`} title={`${named ? `${name} · 专项「${p.title}」` : p.title}（点开直达负责人对话）${standing ? '\n常驻专项' : ''}${p.goal ? `\n${p.goal}` : ''}`} {...hoverProject(qc, p.key)}>
          <span className="a-project-avatar" title={leadBusy && lead ? `负责人 · ${toneWord(toneOf(lead))}` : '负责人'}>
            <RoleAvatar name={p.avatar} />
            {leadBusy && lead ? <i className={`tone-${toneOf(lead)}`} /> : null}
          </span>
          <span className="a-gtitle">{name}</span>
          {/* 负责人资料（v66）：起了名字的写名字，专项名跟在后面灰字；常驻专项带一枚钉 */}
          {named ? <span className="a-gsub">{p.title}</span> : null}
          {standing ? <Pin className="a-gstand" aria-label="常驻专项" /> : null}
        </Link>
        {cnt}
      </div>
      {show ? (
        <div className="a-grpb">
          <TopicZoneCtx.Provider value={zoneValue}>
            {list.map((t: SnapshotTopic) => (
              <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPin} now={now} />
            ))}
          </TopicZoneCtx.Provider>
          {!filtering && (ordered.length > list.length || all) ? (
            <button type="button" className="a-more" onClick={() => setAll(!all)}>
              <LogoSpace />
              {all ? '收起' : `其余 ${ordered.length - list.length} 个话题`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

/** 「群聊」一节的一个群：样子同专项分组，支持实时过滤自动展开 */
const ChatGroup: React.FC<{
  g: SideGroup;
  stoppedKeys: ReadonlySet<string>;
  now: number;
  filtering?: boolean;
  filteredTopics?: SnapshotTopic[];
}> = ({ g, stoppedKeys, now, filtering = false, filteredTopics }) => {
  const loc = useLocation();
  const canPin: boolean = useCanPin();
  const to: string = groupTo(g.key);
  const sourceTopics: SnapshotTopic[] = filteredTopics ?? g.topics;
  const activeTopic: SnapshotTopic | undefined = sourceTopics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
  const onGroup: boolean = loc.pathname === '/topics' && new URLSearchParams(loc.search).get('group') === g.key;
  const attention: boolean = g.waiting > 0 || g.stopped > 0 || g.running > 0;
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref(`grp.c.${g.key}`, '');
    return saved ? saved === '1' : attention;
  });
  const [all, setAll] = useState<boolean>(false);
  const here: string = onGroup ? to : activeTopic ? activeTopic.key : '';
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = filtering ? true : open;
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  const ordered: SnapshotTopic[] = [...sourceTopics.filter(hot).sort(byNumberDesc), ...sourceTopics.filter((t: SnapshotTopic) => !hot(t))];
  const n: number = filtering ? ordered.length : Math.max(SHOW_IN_GROUP, sourceTopics.filter(hot).length);
  let list: SnapshotTopic[] = all || filtering ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const c = groupCount(g);
  const toggle = (): void => {
    setPref(`grp.c.${g.key}`, open ? '0' : '1');
    setOpen(!open);
  };
  return (
    <div className={`a-grp a-chat${show ? ' open' : ''}`}>
      <div className={`a-grph${onGroup ? ' on' : ''}`}>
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
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPin} now={now} />
          ))}
          {!filtering && (ordered.length > list.length || all) ? (
            <button type="button" className="a-more" onClick={() => setAll(!all)}>
              <LogoSpace />
              {all ? '收起' : `其余 ${ordered.length - list.length} 个话题`}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

/** 专项一节标题上的「新建负责人」（v66 project_create）：建一个专项，由这位负责人负责（负责人还是专项的负责人，docs/glossary.md 负责人资料） */
const SideNewLead: React.FC = () => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <>
      <button type="button" className="a-secadd" onClick={() => setOpen(true)} title="新建负责人：建一个专项，起名字、选头像、写职责" data-testid="side-new-lead">
        <Plus aria-hidden="true" />新建负责人
      </button>
      {open ? <NewLeadDialog onClose={() => setOpen(false)} /> : null}
    </>
  );
};

/** 「讨论组」一节的一行：成员头像（牵头人带冠）、组名、最后一句；接力中、到上限、已暂停写在行尾 */
const DiscussionRow: React.FC<{ d: DiscussionSummary }> = ({ d }) => {
  const to: string = discussionTo(d.id);
  const on: boolean = useHere((p: string) => p === to);
  const st = stateOf(d);
  return (
    <Link to={to} className={`a-dz${on ? ' on' : ''}`} title={`讨论组「${d.title}」 · ${st.word}\n${d.members.map((m) => m.name).join('、')}`} {...intentProps(to)} data-testid="side-discussion" data-id={d.id}>
      <FaceRow members={d.members} host={d.host} max={3} size={16} />
      <span className="a-dzt">
        <span className="a-dztt">{d.title}</span>
        <span className="a-dzs">{previewOf(d)}</span>
      </span>
      {st.tone !== 'idle' ? <span className={`a-dzst tone-${st.tone}`}>{st.word}</span> : null}
    </Link>
  );
};

/** 「讨论组」一节（v66，讨论组开着才有；和下面飞书的「群聊」分开）：一组一行，标题上是「新建讨论组」 */
const DiscussionSection: React.FC<{ data: DiscussionsData | undefined; items: DiscussionSummary[]; canCreate: boolean; filtering?: boolean }> = ({ data, items, canCreate, filtering = false }) => {
  const [open, setOpen] = useState<boolean>(false);
  if (filtering && !items.length) return null;
  return (
    <>
      <div className="sec" id="side-discussions" title="你在网页上拉几位负责人（可以再加管家）一起聊的会话；飞书群里的话题在下面「群聊」">
        <span>讨论组</span>
        {canCreate && !filtering ? (
          <button type="button" className="a-secadd" onClick={() => setOpen(true)} title="新建讨论组：选几位负责人，定牵头人" data-testid="side-new-discussion">
            <Plus aria-hidden="true" />新建讨论组
          </button>
        ) : null}
        {items.length ? <span>{items.length}</span> : null}
      </div>
      {items.map((d: DiscussionSummary) => <DiscussionRow key={d.id} d={d} />)}
      {!items.length ? <div className="a-dznone">还没有讨论组：拉几位负责人一起聊，不 @ 时按职责认领由谁接</div> : null}
      {open ? <DiscussionDialog data={data} onClose={() => setOpen(false)} /> : null}
    </>
  );
};

/** 安静的专项：没有等你、停住、在做的话题，且三天没动静（或已经做完、收起） */
const QUIET_DAYS = 3;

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

const p2done = (status: string, quietLong: boolean): boolean => ['做完', '收起', '已取消'].includes(status) || quietLong;

const SideSearch: React.FC<{
  mini: boolean;
  value: string;
  onChange: (v: string) => void;
  onExpand?: () => void;
}> = ({ mini, value, onChange, onExpand }) => {
  const nav = useNavigate();
  const loc = useLocation();
  const ref = React.useRef<HTMLInputElement>(null);
  const composing = React.useRef<boolean>(false);
  const [raw, setRaw] = useState<string>(value);
  useEffect(() => {
    if (!composing.current) setRaw(value);
  }, [value]);
  const { data } = useSnapshot();
  // 输入的是 T 号、快照里有这个话题：回车直接打开它
  const direct = (q: string): SnapshotTopic | undefined => {
    const n: number | null = topicNumberOf(q);
    return n === null ? undefined : data?.topics.find((t: SnapshotTopic) => t.kind === 'topic' && t.number === n);
  };
  useEffect(() => {
    const on = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (mini && onExpand) {
          onExpand();
          window.requestAnimationFrame(() => ref.current?.focus());
        } else {
          ref.current?.focus();
        }
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [mini, onExpand]);
  if (mini) {
    return (
      <button type="button" className="search" aria-label="展开并搜索" title="展开侧栏搜索（⌘K）" onClick={onExpand} style={{ justifyContent: 'center', padding: 0, cursor: 'pointer' }}>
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
    <label className="search">
      <Search />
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
          if (e.key === 'Escape' && (raw || value)) {
            e.preventDefault();
            clear();
            return;
          }
          if (e.key !== 'Enter' || e.nativeEvent.isComposing || composing.current) return;
          const q: string = raw.trim();
          const t: SnapshotTopic | undefined = direct(q);
          if (t) {
            e.preventDefault();
            clear();
            nav(`/topics/${encodeURIComponent(t.key)}`);
          } else if (q) nav(`/search?q=${encodeURIComponent(q)}`, { replace: loc.pathname === '/search' });
        }}
        placeholder="筛专项或话题"
        aria-label="搜索"
        style={{ flex: 1, minWidth: 0, background: 'transparent', border: 0, outline: 0, color: 'var(--t1)', font: 'inherit' }}
      />
      {raw ? (
        <button type="button" className="s1-sclr" aria-label="清空搜索" onClick={clear}>
          <X aria-hidden="true" />
        </button>
      ) : (
        <span className="kbd">⌘K</span>
      )}
    </label>
  );
};

/** 同步点：at 不给时读 lib/syncMeta.ts（只有同步时刻变了它才重画，不带着整份快照） */
export const SyncDot: React.FC<{ at?: string | null }> = ({ at: given }) => {
  const stored: string | null = useSyncedAt();
  const at: string | null | undefined = given === undefined ? stored : given;
  useTick(15000);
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
  const capsule: string = on ? capsuleOf(q.data?.data) : '';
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

/** v48：侧栏「周期任务」：Covey 认 schedule_save 操作才去取条目，推了而且开着才画 */
function useSchedulesNav(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const s = useSchedules(canDo(ops, 'schedule_save'));
  return schedulesOn(ops, s.data);
}

/** 侧栏要画的全部分组和计数（纯计算，Sidebar 里按快照 useMemo）：话题、要你处理、专项分组（在做的、更早的）、不属于专项的话题 */
function sideView(data: SnapshotResponse, now: number, tidy: Parameters<typeof asks>[2]) {
  const topics: SnapshotTopic[] = data.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  // 话题头像一样宽（按最长的号码，至少 T 加三位）：一列标题对成一条线，T7 和 T645 不会让标题错开
  const logoChars: number = topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4);
  const qKeys = new Set<string>(data.questions.map((q) => q.topic_key));
  const a: Asks = asks(data, now, tidy);
  const act: number = askSum(askCounts(a));
  const stoppedKeys: Set<string> = stoppedSet(a);
  const waitingCount: number = topics.filter((t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key)).length;
  const stoppedCount: number = topics.filter((t: SnapshotTopic) => stoppedKeys.has(t.key)).length;
  const resultCount: number = topics.filter((t: SnapshotTopic) => toneOf(t) === 'result').length;
  const running: number = topics.filter((t: SnapshotTopic) => toneOf(t) === 'running').length;
  const ids = new Set<string>(data.projects.map((p: SnapshotProject) => p.key));
  const groups: SideProject[] = data.projects.map((p: SnapshotProject): SideProject => {
    const own: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.project_key === p.key).sort(byRecent);
    return {
      p,
      topics: own,
      waiting: own.filter((t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key)).length,
      stopped: own.filter((t: SnapshotTopic) => stoppedKeys.has(t.key)).length,
      running: own.filter(isRunning).length,
      last: Math.max(p.updated_at, ...own.map((t: SnapshotTopic) => t.updated_at)),
      steady: Math.max(p.started_at ?? 0, ...own.map(steadyAt)),
    };
  });
  const quiet = (x: SideProject): boolean =>
    !x.waiting && !x.stopped && !x.running && !isHalted(x.p) && p2done(x.p.status, now - x.last > QUIET_DAYS * 86400);
  const rank = (x: SideProject): number => (x.waiting || x.stopped || isHalted(x.p) ? 0 : x.running ? 1 : 2);
  const live: SideProject[] = groups.filter((x: SideProject) => !quiet(x)).sort((a: SideProject, b: SideProject) => rank(a) - rank(b) || b.steady - a.steady || a.p.key.localeCompare(b.p.key));
  const old: SideProject[] = groups.filter(quiet).sort((a: SideProject, b: SideProject) => b.last - a.last);
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || qKeys.has(t.key) || stoppedKeys.has(t.key);
  const chats: SideGroup[] = sideGroups(topics, (t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key), (t: SnapshotTopic) => stoppedKeys.has(t.key), isRunning, steadyAt);
  const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => (!t.project_key || !ids.has(t.project_key)) && !t.chat).sort(byRecent);
  const looseHot: SnapshotTopic[] = loose.filter(hot).sort(byNumberDesc);
  const numbered: SnapshotTopic[] = [...looseHot, ...loose.filter((t: SnapshotTopic) => !hot(t) && !!t.number)];
  const unnumbered: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !hot(t) && !t.number);
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  return { topics, qKeys, logoChars, a, act, stoppedKeys, waitingCount, stoppedCount, resultCount, running, groups, live, old, hot, numbered, unnumbered, looseHot, pins, chats };
}

const Sidebar: React.FC<{ mini: boolean; narrowOpen?: boolean; onToggle: () => void; onExpand?: () => void }> = ({ mini, narrowOpen = false, onToggle, onExpand }) => {
  const pend = usePending();
  const pending: number = pend.total;
  const fresh = useSnapshot().data;
  const hold = useHeld(fresh);
  const intents = usePinIntents();
  const canPin: boolean = useCanPin();
  const pinTopic = usePinTopic();
  const renames = useRenameIntents();
  const sideOrder = useSideOrder();
  const [dragItem, setDragItem] = useState<SideDragItem | null>(null);
  const [dragTopic, setDragTopic] = useState<SnapshotTopic | null>(null);
  const [dropOver, setDropOver] = useState<SideDropTarget | null>(null);
  const data = useMemo(() => withRenames(withPins(hold.view, intents), renames), [hold.view, intents, renames]);
  const flip = useFlip<HTMLDivElement>('.ss-row, .ss-h, .ss-more, .a-tp, .sec');
  const loc = useLocation();
  const now: number = useTick(60000);
  const [shown, setShown] = useState<number>(LOOSE_PAGE);
  const [treeQuery, setTreeQuery] = useState<string>('');
  const [filter, setFilter] = useState<SideFilter>('all');
  const scroller = React.useRef<HTMLDivElement>(null);
  const attachScroller = React.useCallback((el: HTMLDivElement | null): void => {
    scroller.current = el;
    flip(el);
  }, [flip]);
  const settingsData = useSettings().data?.data;
  const launchOn: boolean = !!settingsData?.launch;
  // v66：讨论组开着才取讨论组列表、画「讨论组」一节；Covey 认 project_create 才画「新建负责人」
  const groupsOn: boolean = discussionsOn(settingsData?.discussions, settingsData?.ops);
  const groupsQ = useDiscussions(groupsOn);
  const groupItems: DiscussionSummary[] = groupsOn ? groupsQ.data?.data.items ?? [] : [];
  const canNewLead: boolean = canDo(settingsData?.ops, 'project_create');
  const upMark: string = useUpgradeMark();
  const { capsule, held } = useQuotaCapsule();
  const schedOn: boolean = useSchedulesNav();
  const { data: tidy } = useTidy();
  const tidyOn: boolean = !!tidy;
  const [unOpen, setUnOpen] = useState<boolean>(false);
  const [unShown, setUnShown] = useState<number>(LOOSE_PAGE);
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [oldWas, setOldWas] = useState<string>('');
  const settingsHref: string = settingsTo(pend.memory, pend.workspace, mini ? upMark : '');
  const view = useMemo(() => (data ? sideView(data, now, tidy) : null), [data, now, tidy]);
  if (!data || !view) return null;
  const { topics, qKeys, logoChars, act, stoppedKeys, waitingCount, stoppedCount, resultCount, running, groups, live: liveRaw, old, hot, numbered: numberedRaw, unnumbered, looseHot, pins: pinsRaw, chats } = view;
  const live: SideProject[] = applySavedOrder(liveRaw, (x: SideProject) => x.p.key, sideOrder.projects);
  const pins: SnapshotTopic[] = applySavedOrder(pinsRaw, (t: SnapshotTopic) => t.key, sideOrder.pins);
  const numbered: SnapshotTopic[] = applySavedOrder(numberedRaw, (t: SnapshotTopic) => t.key, sideOrder.topics.loose);
  const dragValue: SideDragContextValue = {
    item: dragItem,
    topic: dragTopic,
    over: dropOver,
    begin: (item: SideDragItem, topic?: SnapshotTopic | null) => {
      setDragItem(item);
      setDragTopic(topic ?? null);
      setDropOver(null);
    },
    hover: (target: SideDropTarget | null) => {
      setDropOver((cur: SideDropTarget | null) => {
        if (!target && !cur) return cur;
        if (target && cur && cur.kind === target.kind && cur.key === target.key && cur.zone === target.zone && cur.edge === target.edge) return cur;
        return target;
      });
    },
    end: () => {
      setDragItem(null);
      setDragTopic(null);
      setDropOver(null);
    },
    dropOnProject: (targetKey: string, edge: DropEdge) => {
      if (dragItem?.kind === 'project') {
        saveProjectOrder(reorderKeys(live.map((x: SideProject) => x.p.key), dragItem.key, targetKey, edge));
      }
      setDragItem(null);
      setDragTopic(null);
      setDropOver(null);
    },
    dropOnTopic: (targetTopic: SnapshotTopic, targetZone: TopicZoneInfo, edge: DropEdge) => {
      if (dragItem?.kind === 'topic') {
        const srcTopic: SnapshotTopic | undefined = dragTopic ?? topics.find((t: SnapshotTopic) => t.key === dragItem.key);
        if (dragItem.zone === targetZone.zone) {
          if (targetZone.zone === 'pinned') {
            savePinOrder(reorderKeys(pins.map((t: SnapshotTopic) => t.key), dragItem.key, targetTopic.key, edge));
          } else if (targetZone.zone === 'project' && targetZone.projectKey && dragItem.projectKey === targetZone.projectKey) {
            saveTopicOrder(targetZone.projectKey, reorderKeys(targetZone.keys, dragItem.key, targetTopic.key, edge));
          } else if (targetZone.zone === 'loose') {
            saveTopicOrder('loose', reorderKeys(numbered.map((t: SnapshotTopic) => t.key), dragItem.key, targetTopic.key, edge));
          }
        } else if (targetZone.zone === 'pinned' && srcTopic && canPin) {
          if (!isPinned(srcTopic)) pinTopic(srcTopic, true);
          const pinKeys: string[] = pins.map((t: SnapshotTopic) => t.key);
          const withNew: string[] = pinKeys.includes(srcTopic.key) ? pinKeys : [...pinKeys, srcTopic.key];
          savePinOrder(reorderKeys(withNew, srcTopic.key, targetTopic.key, edge));
        } else if (dragItem.zone === 'pinned' && targetZone.zone !== 'pinned' && srcTopic && canPin) {
          if (isPinned(srcTopic)) pinTopic(srcTopic, false);
        }
      }
      setDragItem(null);
      setDragTopic(null);
      setDropOver(null);
    },
    dropOnPinZone: () => {
      if (dragItem?.kind === 'topic' && dragItem.zone !== 'pinned' && canPin) {
        const srcTopic: SnapshotTopic | undefined = dragTopic ?? topics.find((t: SnapshotTopic) => t.key === dragItem.key);
        if (srcTopic && !isPinned(srcTopic)) pinTopic(srcTopic, true);
      }
      setDragItem(null);
      setDragTopic(null);
      setDropOver(null);
    },
  };
  const looseZone: TopicZoneInfo = { zone: 'loose', keys: numbered.map((t: SnapshotTopic) => t.key), draggable: true };
  const shownN: number = Math.max(shown, looseHot.length);
  const isOn = (t: SnapshotTopic): boolean => loc.pathname === `/topics/${encodeURIComponent(t.key)}`;
  const inProject = (x: SideProject): boolean => {
    const base: string = `/projects/${encodeURIComponent(x.p.key)}`;
    return loc.pathname === base || loc.pathname.startsWith(`${base}/`) || x.topics.some(isOn);
  };
  const oldHere: string = old.find(inProject)?.p.key ?? '';
  if (oldHere !== oldWas) {
    setOldWas(oldHere);
    if (oldHere && !oldOpen) setOldOpen(true);
  }
  const toggleOld = (): void => {
    setPref('grp.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  const kw: string = treeQuery.trim().toLowerCase();
  const filtering: boolean = filter !== 'all' || kw.length > 0;
  const matchStatus = (t: SnapshotTopic): boolean => {
    if (filter === 'all') return true;
    if (filter === 'waiting') return isWaiting(t) || qKeys.has(t.key);
    if (filter === 'stopped') return stoppedKeys.has(t.key);
    if (filter === 'result') return toneOf(t) === 'result';
    return toneOf(t) === 'running';
  };
  const matchQuery = (t: SnapshotTopic, extra = ''): boolean => {
    if (!kw) return true;
    const code: string = t.number ? `t${t.number}` : '';
    const hay: string = `${code} ${t.number ?? ''} ${t.title} ${t.chat?.name ?? ''} ${extra}`.toLowerCase();
    return hay.includes(kw);
  };
  const matchTopic = (t: SnapshotTopic, extra = ''): boolean => matchStatus(t) && matchQuery(t, extra);
  const pickFilter = (next: SideFilter): void => setFilter((cur: SideFilter) => (cur === next && next !== 'all' ? 'all' : next));

  // 过滤后的专项树、群聊与独立话题
  const filteredLive = filtering
    ? live
        .map((x: SideProject) => ({ x, kids: x.topics.filter((t: SnapshotTopic) => matchTopic(t, x.p.title)), projHit: kw ? x.p.title.toLowerCase().includes(kw) : false }))
        .filter((it) => it.kids.length > 0 || (filter === 'all' && it.projHit) || (filter === 'stopped' && isHalted(it.x.p) && (!kw || it.projHit)))
    : null;
  const filteredOld = filtering
    ? old
        .map((x: SideProject) => ({ x, kids: x.topics.filter((t: SnapshotTopic) => matchTopic(t, x.p.title)), projHit: kw ? x.p.title.toLowerCase().includes(kw) : false }))
        .filter((it) => it.kids.length > 0 || (filter === 'all' && it.projHit))
    : null;
  const filteredChats = filtering
    ? chats
        .map((g: SideGroup) => ({ g, kids: g.topics.filter((t: SnapshotTopic) => matchTopic(t, g.name)), grpHit: kw ? g.name.toLowerCase().includes(kw) : false }))
        .filter((it) => it.kids.length > 0 || (filter === 'all' && it.grpHit))
    : null;
  const filteredGroups: DiscussionSummary[] = filtering && filter === 'all' && kw
    ? groupItems.filter((d: DiscussionSummary) => `${d.title} ${d.members.map((m) => m.name).join(' ')}`.toLowerCase().includes(kw))
    : [];
  const filteredLoose: SnapshotTopic[] = filtering
    ? [...numbered, ...unnumbered].filter((t: SnapshotTopic) => matchTopic(t))
    : [];
  const filteredEmpty: boolean = filtering && !(filteredLive?.length || filteredOld?.length || filteredChats?.length || filteredLoose.length || filteredGroups.length);

  return (
    <aside className={`side a-side${mini ? ' mini' : ''}${narrowOpen ? ' narrow-open' : ''}`} {...hold.bind} style={{ '--tw': logoChars } as React.CSSProperties}>
      <div className="brand">
        <img className="logo" src={brandMark} alt="Covey" width={24} height={24} />
        {mini ? null : (
          <>
            <span className="name">Covey</span>
            <SyncDot />
            <span className="sp" />
          </>
        )}
        <button type="button" aria-label={mini ? '展开侧栏' : '收起侧栏'} onClick={onToggle} style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--t3)' }}>
          <PanelLeft />
        </button>
      </div>
      <SideSearch mini={mini} value={treeQuery} onChange={setTreeQuery} onExpand={onExpand} />
      {!mini ? (
        <div className="qf-bar" role="group" aria-label="状态筛选" data-testid="side-quick-filters">
          <button type="button" className={`qf-btn${filter === 'all' ? ' on' : ''}`} aria-pressed={filter === 'all'} onClick={() => pickFilter('all')}>
            <span>全部</span>
            <span className="qf-n">{topics.length}</span>
          </button>
          <button type="button" className={`qf-btn${filter === 'waiting' ? ' on' : ''}`} aria-pressed={filter === 'waiting'} onClick={() => pickFilter('waiting')}>
            <Dot tone="waiting" />
            <span>等你</span>
            <span className="qf-n">{waitingCount}</span>
          </button>
          <button type="button" className={`qf-btn${filter === 'stopped' ? ' on' : ''}`} aria-pressed={filter === 'stopped'} onClick={() => pickFilter('stopped')}>
            <Dot tone="stopped" />
            <span>停住</span>
            <span className="qf-n">{stoppedCount}</span>
          </button>
          <button type="button" className={`qf-btn${filter === 'result' ? ' on' : ''}`} aria-pressed={filter === 'result'} onClick={() => pickFilter('result')}>
            <Dot tone="result" />
            <span>有结果</span>
            <span className="qf-n">{resultCount}</span>
          </button>
          <button type="button" className={`qf-btn${filter === 'running' ? ' on' : ''}`} aria-pressed={filter === 'running'} onClick={() => pickFilter('running')}>
            <Dot tone="running" />
            <span>在做</span>
            <span className="qf-n">{running}</span>
          </button>
        </div>
      ) : null}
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
      <div ref={attachScroller} className="side-scroll" style={{ overflowY: 'auto', flex: 1, minHeight: 0 }} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div>
          {launchOn && !data.butler_key ? <SideNew mini={mini} /> : null}
          <SideHall mini={mini} />
          <SideBoard mini={mini} act={act} running={running} />
          {schedOn ? <SideSchedules mini={mini} /> : null}
          {mini ? (
            <MiniTopics hotOnes={topics.filter(hot).sort(byNumberDesc).slice(0, 12)} pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} />
          ) : filtering ? (
            <>
              {filteredLive?.length || filteredOld?.length ? (
                <div className="sec" id="side-projects">
                  <Link to="/projects" className="a-secl" title="专项一览">专项</Link>
                  <span>{(filteredLive?.length ?? 0) + (filteredOld?.length ?? 0)}</span>
                </div>
              ) : null}
              {filteredLive?.map(({ x, kids }) => (
                <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} now={now} filtering filteredTopics={kids} />
              ))}
              {filteredOld?.map(({ x, kids }) => (
                <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} now={now} filtering filteredTopics={kids} />
              ))}
              {filteredGroups.length ? <DiscussionSection data={groupsQ.data?.data} items={filteredGroups} canCreate={false} filtering /> : null}
              {filteredChats?.length ? (
                <div className="sec" id="side-groups">
                  <span>群聊</span>
                  <span>{filteredChats.length}</span>
                </div>
              ) : null}
              {filteredChats?.map(({ g, kids }) => (
                <ChatGroup key={g.key} g={g} stoppedKeys={stoppedKeys} now={now} filtering filteredTopics={kids} />
              ))}
              {filteredLoose.length ? (
                <>
                  <div className="sec a-sech" id="side-topics">
                    <span>独立话题 <b className="a-secn">{filteredLoose.length}</b></span>
                  </div>
                  {filteredLoose.map((t: SnapshotTopic) => (
                    <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPin} now={now} />
                  ))}
                </>
              ) : null}
              {filteredEmpty ? (
                <div className="s1-tree-empty">
                  <span>没有匹配的话题或专项</span>
                  <button type="button" className="btn sm" onClick={() => { setFilter('all'); setTreeQuery(''); }}>清空筛选</button>
                </div>
              ) : null}
              {kw ? (
                <Link to={`/search?q=${encodeURIComponent(treeQuery.trim())}`} className="s1-fullsearch">
                  <Search aria-hidden="true" />
                  <span>全站搜索对话与记忆 “{treeQuery.trim()}”</span>
                </Link>
              ) : null}
            </>
          ) : (
            <SideDragCtx.Provider value={dragValue}>
              {pins.length ? <PinnedGroup pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} /> : dragItem?.kind === 'topic' && canPin ? (
                <div
                  className={`a-pin-drop${dropOver?.kind === 'pinzone' ? ' drag-over' : ''}`}
                  data-testid="side-pin-dropzone"
                  onDragOver={(e: React.DragEvent) => {
                    e.preventDefault();
                    e.dataTransfer.dropEffect = 'move';
                    dragValue.hover({ kind: 'pinzone', key: 'pinned' });
                  }}
                  onDrop={(e: React.DragEvent) => {
                    e.preventDefault();
                    e.stopPropagation();
                    dragValue.dropOnPinZone();
                  }}
                >
                  拖到这里置顶
                </div>
              ) : null}
              {groups.length || tidyOn || canNewLead ? (
                <div className="sec" id="side-projects">
                  <Link to="/projects" className="a-secl" title="专项一览">专项</Link>
                  {canNewLead ? <SideNewLead /> : null}
                  {tidyOn ? <TidyButton compact /> : null}
                  {groups.length ? <span>{groups.length}</span> : null}
                </div>
              ) : null}
              {live.map((x: SideProject) => (
                <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} now={now} topicOrder={sideOrder.topics[x.p.key]} draggableProject />
              ))}
              {old.length ? (
                <section className={`a-archive${oldOpen ? ' open' : ''}`} aria-label="更早的专项">
                  <button type="button" className="a-archive-toggle" aria-expanded={oldOpen} aria-controls="side-earlier-projects" onClick={toggleOld}>
                    <span>更早的专项</span>
                    <span className="a-archive-count">{old.length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {oldOpen ? (
                    <div className="a-archive-list" id="side-earlier-projects">
                      {old.map((x: SideProject) => (
                        <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} now={now} topicOrder={sideOrder.topics[x.p.key]} />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {groupsOn ? <DiscussionSection data={groupsQ.data?.data} items={groupItems} canCreate={canDo(settingsData?.ops, 'discuss_create')} /> : null}
              {chats.length ? (
                <div className="sec" id="side-groups" title="群里 @ 机器人开的话题，一个群一行">
                  <span>群聊</span>
                  <span>{chats.length}</span>
                </div>
              ) : null}
              {chats.map((g: SideGroup) => <ChatGroup key={g.key} g={g} stoppedKeys={stoppedKeys} now={now} />)}
              <div className="sec a-sech" id="side-topics" title={groups.length || chats.length ? '不属于专项、不在群里的话题' : undefined}>
                <span>最近话题 <b className="a-secn">{numbered.length}</b></span>
              </div>
              <TopicZoneCtx.Provider value={looseZone}>
                {numbered.slice(0, shownN).map((t: SnapshotTopic) => (
                  <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPin} now={now} />
                ))}
              </TopicZoneCtx.Provider>
              {numbered.length > shownN ? (
                <LoadMore root={scroller} at={shownN} left={numbered.length - shownN} onMore={() => setShown(shownN + LOOSE_PAGE)} />
              ) : null}
              {unnumbered.length ? (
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
                        {unnumbered.slice(0, unShown).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} pin={canPin} now={now} />)}
                        {unnumbered.length > unShown ? (
                          <LoadMore root={scroller} at={unShown} left={unnumbered.length - unShown} onMore={() => setUnShown(unShown + LOOSE_PAGE)} />
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </>
              ) : null}
            </SideDragCtx.Provider>
          )}
        </div>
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
};

/** 电脑侧栏和拖宽的把手：单独订阅“侧栏收起”，窄桌面（768–1023px）默认图标轨、可按需浮层展开专项树 */
export const SideArea: React.FC = () => {
  const userCollapsed: boolean = useCollapsed();
  const wide: boolean = useIsWide();
  const loc = useLocation();
  const [narrowOpen, setNarrowOpen] = useState<boolean>(false);
  const collapsed: boolean = userCollapsed || !wide;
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
  const mini: boolean = wide ? userCollapsed : !narrowOpen;
  const onToggle = (): void => {
    if (!wide) setNarrowOpen((v: boolean) => !v);
    else setCollapsed(!userCollapsed);
  };
  const onExpand = (): void => {
    if (!wide) setNarrowOpen(true);
    else setCollapsed(false);
  };
  return (
    <>
      {!wide && narrowOpen ? <div className="side-narrow-scrim" aria-hidden="true" onClick={() => setNarrowOpen(false)} /> : null}
      <Sidebar mini={mini} narrowOpen={!wide && narrowOpen} onToggle={onToggle} onExpand={onExpand} />
      {collapsed ? null : <PaneHandle spec={SIDE_PANE} />}
    </>
  );
};
