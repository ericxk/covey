/** 电脑的侧栏（从 Shell.tsx 搬出来，T1171）：新话题、大厅、看板、周期任务、设置几个入口，专项分组和话题行、搜索、同步点，以及收起的窄条。 */
import React, { useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { CalendarClock, ChevronRight, Gauge, LayoutDashboard, PanelLeft, Plus, Search, Settings } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { hoverPrefetch, hoverProject, useSettings, useSnapshot, useTidy, useQuota, useSchedules } from '@client/src/hooks/use-workbench';
import { intentProps, useNavOn } from '@client/src/lib/navIntent';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { ageMs } from './format';
import { byNumberDesc, byRecent, isRunning, isWaiting, pref, setPref, steadyAt, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { setCollapsed, useCollapsed } from './store';
import { ThemeToggle } from './ThemeToggle';
import { listTone } from './topicText';
import brandMark from './brand/covey.svg';
import { askCounts, asks, askSum, haltWords, isHalted, stoppedSet, type Asks } from './projectData';
import { PaneHandle } from './PaneHandle';
import { StatusGroups } from './StatusGroups';
import { TidyButton } from './Tidy';
import { useHeld } from './sideHold';
import { useFlip } from './flip';
import { SIDE_PANE } from './panes';
import { capsuleOf } from './quota';
import { schedulesOn } from './schedules';
import { canDo } from './webOps';
import { PinButton, useCanPin, usePinIntents } from './PinBits';
import { SideMenu, onRowMenu, stopRename, useRenaming, useSideMenuOn } from './SideMenu';
import { RenameInput, useRenameIntents } from './TitleEdit';
import { withRenameIntents, type RenameIntent } from '@client/src/data/topicRename';
import { isPinned, pinnedTopics, pinsShown, withPinIntents, type PinIntent } from '@client/src/data/topicPins';
import { settingsTo } from './pathsDevices';
import { HallIcon, useHere, usePending, pendingWords, useUpgradeMark, onBoard, onHall } from './shellNav';
import { byMember, groupCount, groupTo, sideGroups, starterWords, type SideGroup } from './groups';
import { useIsWide } from '@client/src/hooks/use-breakpoint';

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
const TopicRow = React.memo(function TopicRow({ t, active: here, stopped, mini, pin, bright }: { t: SnapshotTopic; active: boolean; stopped?: boolean; mini?: boolean; pin?: boolean; bright?: boolean }) {
  const qc = useQueryClient();
  const tn: ToneKey = stopped ? 'stopped' : listTone(t);
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const to: string = `/topics/${encodeURIComponent(t.key)}`;
  // 按下就亮（lib/navIntent.ts）：不等话题页画完
  const active: boolean = useNavOn((p: string) => p === to, here ? to : '');
  // 右键菜单（SideMenu.tsx）：改名就在这一行改，置顶、新标签页、复制链接
  const menuOn: boolean = useSideMenuOn() && !mini && t.kind === 'topic';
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
  const row = (
    <Link
      to={to}
      className={`a-tp${active ? ' on' : ''}${t.unseen ? ' unseen' : ''}${!bright && (tn === 'cancelled' || tn === 'idle') ? ' dim' : ''}`}
      title={name}
      aria-label={t.unseen ? `${name}（做完还没看）` : name}
      {...hoverPrefetch(qc, t.key)}
      {...intentProps(to)}
      onContextMenu={menuOn ? (e: React.MouseEvent) => onRowMenu(t, e, rid) : undefined}
    >
      {/* 夜航 v2：一行一条不折行；T645：行首是话题头像（彩色 T 号，状态点在它右下角），标题左对齐成一条线，行尾不再写 T 号 */}
      <TopicLogo n={t.number} tone={tn} />
      <span className="a-tt">{t.title}</span>
      {/* v61：群里同事开的话题，行尾写是谁（用户自己开的不写） */}
      {byMember(t) ? <span className="a-tby">{starterWords(t).replace(/发起$/u, '')}</span> : null}
      {t.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
    </Link>
  );
  // 链接里不能套按钮：图钉是链接的兄弟，叠在行尾的固定位置，悬停、键盘停到这一行时才露出来，不挤标题
  // 钉住的（pinned）图钉常驻、强调色，在哪个列表里都看得出来；没钉的悬停才露出
  return pin && t.kind === 'topic' ? <div className={`a-tpw${isPinned(t) ? ' pinned' : ''}`}>{row}<PinButton t={t} className="a-pinb" /></div> : row;
});

/** 侧栏最上面的「置顶」（v59，T1173；用户定的：在要你处理上面，一行一条）：按置顶先后，超过 PIN_SHOWN 个时其余折成“其余 N 个置顶”，
 *  展开与否记在这台浏览器上（同“在做”的展开）。没有置顶的话题时整块不画 */
const PinnedGroup: React.FC<{ pins: SnapshotTopic[]; isOn: (t: SnapshotTopic) => boolean; stoppedKeys: ReadonlySet<string> }> = ({ pins, isOn, stoppedKeys }) => {
  const [open, setOpen] = useState<boolean>(() => pref('grp.pinned', '0') === '1');
  const n: number = pinsShown(pins.length, open);
  const toggle = (): void => {
    setPref('grp.pinned', open ? '0' : '1');
    setOpen(!open);
  };
  return (
    <div className="a-pins" aria-label="置顶">
      <div className="sec ss-h">
        <span>置顶</span>
        <b>{pins.length}</b>
      </div>
      {pins.slice(0, n).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin bright />)}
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

/** 组里先列要紧的（等你、停住、在做），再补最近的，凑到 SHOW_IN_GROUP 个；其余收成“其余 N 个话题” */
const SHOW_IN_GROUP = 3;

const ProjectGroup: React.FC<{ x: SideProject; snap: SnapshotResponse; stoppedKeys: ReadonlySet<string> }> = ({ x, snap, stoppedKeys }) => {
  const loc = useLocation();
  const qc = useQueryClient();
  const { p } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const canPin: boolean = useCanPin();
  const activeTopic: SnapshotTopic | undefined = x.topics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
  const onProject: boolean = loc.pathname === base || loc.pathname.startsWith(`${base}/`);
  // 有等你、停住或在做的话题（或专项自己被护栏停住）时默认展开；手动收起过的照手动的
  const attention: boolean = x.waiting > 0 || x.stopped > 0 || x.running > 0 || isHalted(p);
  // 手动收起展开过的偏好：挂上时读一次（以前每次重画都读 localStorage，快照一变就乘以专项数）
  const [open, setOpen] = useState<boolean>(() => {
    const saved: string = pref(`grp.${p.key}`, '');
    return saved ? saved === '1' : attention;
  });
  const [all, setAll] = useState<boolean>(false);
  // 走进这个专项（点了专项名，或打开了它的一个话题）就展开，看得到它的话题；不记成偏好，箭头照样能收起
  const here: string = onProject ? base : activeTopic ? activeTopic.key : '';
  const [was, setWas] = useState<string>('');
  if (here !== was) {
    setWas(here);
    if (here && !open) setOpen(true);
  }
  const show: boolean = open;
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  // 等你、在做、停住的在前，按编号（T779：在跑的 updated_at 每次同步都变，照它排几个在跑的会来回换位）；其余按最近
  const ordered: SnapshotTopic[] = [...x.topics.filter(hot).sort(byNumberDesc), ...x.topics.filter((t: SnapshotTopic) => !hot(t))];
  const n: number = Math.max(SHOW_IN_GROUP, x.topics.filter(hot).length);
  let list: SnapshotTopic[] = all ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const lead: SnapshotTopic | undefined = snap.topics.find((t: SnapshotTopic) => t.key === p.lead_topic_key);
  // 护栏停住的专项自己也算一件停住了（和看板、飞书一个数），名字后面的数是红的
  const halted: boolean = isHalted(p);
  const cnt: React.ReactNode = x.waiting || x.stopped || halted
    ? <em className={`a-cnt wait${halted ? ' halt' : ''}`} title={`${x.waiting} 等你 · ${x.stopped + (halted ? 1 : 0)} 停住了${halted ? `（专项${haltWords(p)}）` : ''}`}>{x.waiting + x.stopped + (halted ? 1 : 0)}</em>
    : x.running ? <em className="a-cnt run" title={`${x.running} 在做`}>{x.running}</em> : null;
  const toggle = (): void => {
    setPref(`grp.${p.key}`, show ? '0' : '1');
    setOpen(!show);
  };
  // 头像和专项名共用一个入口；状态点仍表示负责人在做或等你。
  const leadBusy: boolean = !!lead && (isRunning(lead) || isWaiting(lead));
  return (
    <div className={`a-grp${show ? ' open' : ''}`}>
      <div className={`a-grph${onProject ? ' on' : ''}`}>
        <button type="button" className="a-chev" aria-label={show ? `收起 ${p.title}` : `展开 ${p.title}`} aria-expanded={show} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link to={base} className={`a-gname${onProject ? ' on' : ''}`} title={p.goal ? `${p.title}\n${p.goal}` : p.title} {...hoverProject(qc, p.key)}>
          <span className="a-project-avatar" title={leadBusy && lead ? `负责人 · ${toneWord(toneOf(lead))}` : '负责人'}>
            <RoleAvatar name={p.avatar} />
            {leadBusy && lead ? <i className={`tone-${toneOf(lead)}`} /> : null}
          </span>
          <span className="a-gtitle">{p.title}</span>
        </Link>
        {cnt}
      </div>
      {show ? (
        <div className="a-grpb">
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPin} />
          ))}
          {ordered.length > list.length || all ? (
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

/** 「群聊」一节的一个群（v61，UI 拍板 U36，样张 A）：样子同专项分组，头像位置是“#”，名字点了去这个群的话题列表（/topics?group=）；
 *  有等你、停住或在做的话题时默认展开，手动收起展开过的照手动的（记在这台浏览器上）；组里先列要紧的，再补最近的，凑到 SHOW_IN_GROUP 个 */
const ChatGroup: React.FC<{ g: SideGroup; stoppedKeys: ReadonlySet<string> }> = ({ g, stoppedKeys }) => {
  const loc = useLocation();
  const canPin: boolean = useCanPin();
  const to: string = groupTo(g.key);
  const activeTopic: SnapshotTopic | undefined = g.topics.find((t: SnapshotTopic) => loc.pathname === `/topics/${encodeURIComponent(t.key)}`);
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
  const hot = (t: SnapshotTopic): boolean => isWaiting(t) || isRunning(t) || stoppedKeys.has(t.key);
  const ordered: SnapshotTopic[] = [...g.topics.filter(hot).sort(byNumberDesc), ...g.topics.filter((t: SnapshotTopic) => !hot(t))];
  const n: number = Math.max(SHOW_IN_GROUP, g.topics.filter(hot).length);
  let list: SnapshotTopic[] = all ? ordered : ordered.slice(0, n);
  if (activeTopic && !list.includes(activeTopic)) list = [...list, activeTopic];
  const c = groupCount(g);
  const toggle = (): void => {
    setPref(`grp.c.${g.key}`, open ? '0' : '1');
    setOpen(!open);
  };
  return (
    <div className={`a-grp a-chat${open ? ' open' : ''}`}>
      <div className={`a-grph${onGroup ? ' on' : ''}`}>
        <button type="button" className="a-chev" aria-label={open ? `收起 ${g.name}` : `展开 ${g.name}`} aria-expanded={open} onClick={toggle}>
          <ChevronRight />
        </button>
        <Link to={to} className={`a-gname${onGroup ? ' on' : ''}`} title={`${g.name}${g.left ? '（机器人已不在群里）' : ''}`} {...intentProps(to)}>
          <span className="a-gav" aria-hidden="true">#</span>
          <span className="a-gtitle">{g.name}</span>
        </Link>
        {c ? <em className={`a-cnt ${c.loud ? 'wait' : 'run'}`} title={`${g.waiting} 等你 · ${g.stopped} 停住了 · ${g.running} 在做`}>{c.n}</em> : null}
      </div>
      {open ? (
        <div className="a-grpb">
          {list.map((t: SnapshotTopic) => (
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} pin={canPin} />
          ))}
          {ordered.length > list.length || all ? (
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

const SideSearch: React.FC<{ mini: boolean }> = ({ mini }) => {
  const nav = useNavigate();
  const loc = useLocation();
  const ref = React.useRef<HTMLInputElement>(null);
  const [value, setValue] = useState<string>('');
  const { data } = useSnapshot();
  // 输入的是 T 号、快照里有这个话题：回车直接打开它
  const direct = (): SnapshotTopic | undefined => {
    const n: number | null = topicNumberOf(value);
    return n === null ? undefined : data?.topics.find((t: SnapshotTopic) => t.kind === 'topic' && t.number === n);
  };
  useEffect(() => {
    const on = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        ref.current?.focus();
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, []);
  // 中文输入法组字时不跳（拼音还没选成字，T1253）：组字结束再按最后的字跳
  const composing = React.useRef<boolean>(false);
  const [settled, setSettled] = useState<number>(0);
  useEffect(() => {
    const q: string = value.trim();
    if (composing.current) return undefined;
    const id: number = window.setTimeout(() => {
      if (q) nav(`/search?q=${encodeURIComponent(q)}`, { replace: loc.pathname === '/search' });
    }, 300);
    return () => window.clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, settled]);
  if (mini) {
    return (
      <div className="search" style={{ justifyContent: 'center', padding: 0 }}>
        <Search />
      </div>
    );
  }
  return (
    <label className="search">
      <Search />
      <input
        ref={ref}
        value={value}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setValue(e.target.value)}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; setSettled((n: number) => n + 1); }}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key !== 'Enter' || e.nativeEvent.isComposing) return;
          const t: SnapshotTopic | undefined = direct();
          if (t) {
            e.preventDefault();
            setValue('');
            nav(`/topics/${encodeURIComponent(t.key)}`);
          } else if (value.trim()) nav(`/search?q=${encodeURIComponent(value.trim())}`, { replace: loc.pathname === '/search' });
        }}
        placeholder="搜索话题、对话或 T 号"
        aria-label="搜索"
        style={{ flex: 1, minWidth: 0, background: 'transparent', border: 0, outline: 0, color: 'var(--t1)', font: 'inherit' }}
      />
      <span className="kbd">⌘K</span>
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
  // 要你处理：和看板、手机标签栏同一个数（projectData.ts asks）：管家、负责人的题，整理专项的建议，可能卡住，护栏停住的专项都算；
  // 数的就是「要你处理」列出的那几行（askCounts），不拿 Covey 另推的 asks 条目盖（T978）
  const a: Asks = asks(data, now, tidy);
  const act: number = askSum(askCounts(a));
  const stoppedKeys: Set<string> = stoppedSet(a);
  // “N 在做”同看板结论带：可能卡住的算在要你处理里，不再数一遍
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
  // v61：群里的话题在「群聊」一节（chats），不进最近话题
  const chats: SideGroup[] = sideGroups(topics, (t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key), (t: SnapshotTopic) => stoppedKeys.has(t.key), isRunning, steadyAt);
  const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => (!t.project_key || !ids.has(t.project_key)) && !t.chat).sort(byRecent);
  const looseHot: SnapshotTopic[] = loose.filter(hot).sort(byNumberDesc);
  const numbered: SnapshotTopic[] = [...looseHot, ...loose.filter((t: SnapshotTopic) => !hot(t) && !!t.number)];
  const unnumbered: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !hot(t) && !t.number);
  const pins: SnapshotTopic[] = pinnedTopics(topics);  // 置顶（v59）：按置顶先后
  return { topics, logoChars, a, act, stoppedKeys, running, groups, live, old, hot, numbered, unnumbered, looseHot, pins, chats };
}

const Sidebar: React.FC<{ mini: boolean }> = ({ mini }) => {
  // 记忆、工作空间都不在主导航里，在设置左侧目录（模型下面依次是工作空间、记忆）；两项的待审核数之和挂在左下角「设置」上（B1）
  const pend = usePending();
  const pending: number = pend.total;
  // 鼠标在侧栏里时先画它进来那刻的快照，移出或停着不动几秒再换新的：每秒的同步不让正要点的那行从鼠标底下挪走（sideHold.ts）
  const fresh = useSnapshot().data;
  const hold = useHeld(fresh);
  const intents = usePinIntents();
  const canPin: boolean = useCanPin();
  const renames = useRenameIntents();
  const data = useMemo(() => withRenames(withPins(hold.view, intents), renames), [hold.view, intents, renames]);
  // 侧栏的行挪位置时滑过去（flip.ts）
  const flip = useFlip<HTMLDivElement>('.ss-row, .ss-h, .ss-more, .a-tp, .sec');
  const collapsed: boolean = useCollapsed();
  const loc = useLocation();
  const now: number = useTick(60000);
  const [shown, setShown] = useState<number>(LOOSE_PAGE);
  const scroller = React.useRef<HTMLDivElement>(null);
  const attachScroller = React.useCallback((el: HTMLDivElement | null): void => {
    scroller.current = el;
    flip(el);
  }, [flip]);
  const launchOn: boolean = !!useSettings().data?.data?.launch;
  const upMark: string = useUpgradeMark();
  const { capsule, held } = useQuotaCapsule();
  const schedOn: boolean = useSchedulesNav();
  const { data: tidy } = useTidy();  // 整理专项要你定的建议：算进要你处理（同看板）
  const tidyOn: boolean = !!tidy;
  const [unOpen, setUnOpen] = useState<boolean>(false);
  const [unShown, setUnShown] = useState<number>(LOOSE_PAGE);
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [oldWas, setOldWas] = useState<string>('');
  // 导航项亮不亮：各项自己订阅去向（SideHall 等，useHere），侧栏整块不跟着按下、点击重画（T1081 三期）
  // 左下角「设置」先去待处理的那一类（记忆、工作空间、更新）
  const settingsHref: string = settingsTo(pend.memory, pend.workspace, mini ? upMark : '');
  // 全量话题的分组、计数只在快照（或整理建议、分钟钟点）变了时算（T1081 三期：以前侧栏每次重画都把 960 个话题遍历几遍）
  const view = useMemo(() => (data ? sideView(data, now, tidy) : null), [data, now, tidy]);
  if (!data || !view) return null;
  const { topics, logoChars, a, act, stoppedKeys, running, groups, live, old, hot, numbered, unnumbered, looseHot, pins, chats } = view;
  const shownN: number = Math.max(shown, looseHot.length);
  const isOn = (t: SnapshotTopic): boolean => loc.pathname === `/topics/${encodeURIComponent(t.key)}`;
  // 走进一个更早的专项（它的页或它的话题）时把“更早的专项”打开，侧栏里看得到自己在哪；不记成偏好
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
  return (
    <aside className={`side a-side${mini ? ' mini' : ''}`} {...hold.bind} style={{ '--tw': logoChars } as React.CSSProperties}>
      <div className="brand">
        <img className="logo" src={brandMark} alt="Covey" width={24} height={24} />
        {mini ? null : (
          <>
            <span className="name">Covey</span>
            <SyncDot />
            <span className="sp" />
          </>
        )}
        <button type="button" aria-label={mini ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!collapsed)} style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--t3)' }}>
          <PanelLeft />
        </button>
      </div>
      <SideSearch mini={mini} />
      {!capsule && held && !mini ? (
        <div className="qcap" aria-hidden="true" style={{ visibility: 'hidden' }}><i /><span>{held}</span><ChevronRight aria-hidden="true" /></div>
      ) : null}
      {capsule && !mini ? (
        <Link to="/settings/quota" className="qcap" title="账号与额度">
          <i />
          {/* “· 11月27日 02:24 恢复”整块换行，不把“恢复”一个词甩到下一行 */}
          <span>{capsule.split(' · ').map((part: string, i: number) => (i ? <React.Fragment key={i}> · <span className="qcap-w">{part}</span></React.Fragment> : part))}</span>
          <ChevronRight aria-hidden="true" />
        </Link>
      ) : null}
      {/* 收起成窄条时：同样的条件，一个带红点的小图标（悬停是胶囊那句话），点了到设置 → 账号与额度 */}
      {capsule && mini ? (
        <Link to="/settings/quota" className="qcap-mini" title={capsule} aria-label={capsule}>
          <Gauge aria-hidden="true" />
          <i aria-hidden="true" />
        </Link>
      ) : null}
      <div ref={attachScroller} className="side-scroll" style={{ overflowY: 'auto', flex: 1, minHeight: 0 }} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div>
          {/* 开新话题只在大厅里开（T1022）：大厅输入框切到「开新话题」就是；管家关着、没有大厅的部署才单列「新话题」 */}
          {launchOn && !data.butler_key ? (
            <SideNew mini={mini} />
          ) : null}
          <SideHall mini={mini} />
          <SideBoard mini={mini} act={act} running={running} />
          {schedOn ? <SideSchedules mini={mini} /> : null}
          {mini ? (
            <MiniTopics hotOnes={topics.filter(hot).sort(byNumberDesc).slice(0, 12)} pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} />
          ) : (
            <>
              {pins.length ? <PinnedGroup pins={pins} isOn={isOn} stoppedKeys={stoppedKeys} /> : null}
              <StatusGroups a={a} data={data} running={topics.filter((t: SnapshotTopic) => t.kind === 'topic' && toneOf(t) === 'running')} now={now} />
              {groups.length || tidyOn ? (
                <div className="sec" id="side-projects">
                  {/* 点“专项”打开专项一览（/projects，一个专项一张简报卡）：电脑上没有底部标签栏，从这里进 */}
                  <Link to="/projects" className="a-secl" title="专项一览">专项</Link>
                  {/* 「整理」（开了整理专项才有）：原来在看板右栏的专项块上，那一块去掉后挪到这里，每一页都点得到（T973） */}
                  {tidyOn ? <TidyButton compact /> : null}
                  {groups.length ? <span>{groups.length}</span> : null}
                </div>
              ) : null}
              {live.map((x: SideProject) => (
                <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} />
              ))}
              {old.length ? (
                <section className={`a-archive${oldOpen ? ' open' : ''}`} aria-label="更早的专项">
                  <button type="button" className="a-archive-toggle" aria-expanded={oldOpen} aria-controls="side-earlier-projects" onClick={toggleOld}>
                    <span>更早的专项</span>
                    <span className="a-archive-count">{old.length}</span>
                    <ChevronRight aria-hidden="true" />
                  </button>
                  {/* 分组只负责收放；里面仍是同一级专项，不套用子话题的缩进和竖线。 */}
                  {oldOpen ? (
                    <div className="a-archive-list" id="side-earlier-projects">
                      {old.map((x: SideProject) => (
                        <ProjectGroup key={x.p.key} x={x} snap={data} stoppedKeys={stoppedKeys} />
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {chats.length ? (
                <div className="sec" id="side-groups" title="群里 @ 机器人开的话题，一个群一行">
                  <span>群聊</span>
                  <span>{chats.length}</span>
                </div>
              ) : null}
              {chats.map((g: SideGroup) => <ChatGroup key={g.key} g={g} stoppedKeys={stoppedKeys} />)}
              <div className="sec a-sech" id="side-topics" title={groups.length || chats.length ? '不属于专项、不在群里的话题' : undefined}>
                <span>最近话题 <b className="a-secn">{numbered.length}</b></span>
              </div>
              {numbered.slice(0, shownN).map((t: SnapshotTopic) => (
                <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} pin={canPin} />
              ))}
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
                      // 未编号的能有几百个：同最近话题，先画一页，滚到附近再接着画（以前一展开全画）
                      <div className="a-grpb">
                        {unnumbered.slice(0, unShown).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} pin={canPin} />)}
                        {unnumbered.length > unShown ? (
                          <LoadMore root={scroller} at={unShown} left={unnumbered.length - unShown} onMore={() => setUnShown(unShown + LOOSE_PAGE)} />
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </>
              ) : null}
            </>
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

/** 电脑侧栏和拖宽的把手：单独订阅“侧栏收起”，收起展开只重画这一块，不带着整个外壳（T1081 二期） */
export const SideArea: React.FC = () => {
  // 768–1023（平板竖屏、飞书桌面窄窗）侧栏只有图标（T1253），宽屏照旧按你收没收起
  const userCollapsed: boolean = useCollapsed();
  const wide: boolean = useIsWide();
  const collapsed: boolean = userCollapsed || !wide;
  return (
    <>
      <Sidebar mini={collapsed} />
      {collapsed ? null : <PaneHandle spec={SIDE_PANE} />}
    </>
  );
};
