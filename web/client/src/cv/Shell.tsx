/// <reference types="vite/client" />
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, Outlet, useLocation, useNavigate, useNavigationType, useMatch } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, CalendarClock, ChevronDown, ChevronRight, FolderOpen, Gauge, LayoutDashboard, ListTree, MessagesSquare, PanelLeft, Plus, Search, Settings, Share2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshotCache } from '@client/src/hooks/use-snapshot-cache';
import { abortPrefetch, hoverPrefetch, hoverProject, setPollPath, snapshotFetched, topicOfPath, useSettings, useSnapshot, useTidy, useWarmup, useMemoryMode, useQuota, useSchedules, useUpgrade } from '@client/src/hooks/use-workbench';
import { cancelPendingGo, intentProps, setNavigator, settleIntent, useNavIntentStore, useNavOn, type NavIntent, type NavOpts } from '@client/src/lib/navIntent';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { KeepAlivePool, type KeepSpec } from '@client/src/lib/keepAlive';
import Board from './Board';
import { ButlerPage, preloadPages, TopicsPage } from './pages';
import { ageMs, errorText } from '@client/src/lib/workbench-format';
import { byNumberDesc, byRecent, isRunning, isWaiting, pref, setPref, steadyAt, toneOf, toneWord, topicNumberOf, type ToneKey } from './lib';
import { Avatar, Dot, useTick } from './ui';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { applyChrome, getUi, setCollapsed, useCollapsed } from './store';
import { useRoomLab } from './roomLab';
import { bootQuietLeft, endBootQuiet } from '@client/src/lib/bootQuiet';
import { ThemeToggle } from './ThemeToggle';
import { listTone } from './topicText';
import brandMark from './brand/covey.svg';

/** 大厅的图标：和看板、记忆一样是线条图标（侧栏和手机标签栏同一个）；管家头像只给管家自己，Covey 的鹌鹑只在品牌位 */
const HallIcon = MessagesSquare;
import { askCounts, asks, askSum, haltWords, isHalted, stoppedSet, type Asks } from './projectData';
import { PaneHandle } from './PaneHandle';
import { StatusGroups } from './StatusGroups';
import { TidyButton } from './Tidy';
import { useHeld } from './sideHold';
import { useFlip } from './flip';
import { useKeyboardFit, useNoZoom, usePageMotion } from './pageMotion';
import { SIDE_PANE, showSavedPanes } from './panes';
import { upgradeMark } from './upgrade';
import { capsuleOf } from './quota';
import { schedulesOn } from './schedules';
import { canDo } from './v34';
import './covey.css';
import './layout-a.css';
import './night.css';
import './reading.css';
import './v2.css';
import './tags.css';
import { warmupDelay } from './warmup';
import { memoryPending, settingsTo, workspacePending } from './pathsDevices';
import './sidebar.css';
import './unify.css';
import './v3.css';
import './upgrade.css';
import './quota.css';
// 手感与稳定（T1002）：滚动边界、触屏反馈、输入框字号、平板的标签栏、抽屉进出场。放在所有样式之后
import './feel.css';
// 手机端布局（T1022）：输入区底座、页头胶囊、设置的选择按钮和贴底弹层、话题页
import './mobile.css';
// 灵敏度（T1081）：按钮当场反馈、动画只动 transform/opacity、导航进度条、分包占位。放在最后
import './snappy.css';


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

/** 一级导航项亮不亮（按下就按去向亮，lib/navIntent.ts）：侧栏、底栏的每一项自己订阅（T1081 三期），整块不跟着按下、点击重画 */
function useHere(match: (p: string) => boolean): boolean {
  const loc = useLocation();
  return useNavOn(match, loc.pathname);
}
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
const TopicRow = React.memo(function TopicRow({ t, active: here, stopped, mini }: { t: SnapshotTopic; active: boolean; stopped?: boolean; mini?: boolean }) {
  const qc = useQueryClient();
  const tn: ToneKey = stopped ? 'stopped' : listTone(t);
  const name: string = `${t.number ? `T${t.number} ` : ''}${t.title}`;
  const to: string = `/topics/${encodeURIComponent(t.key)}`;
  // 按下就亮（lib/navIntent.ts）：不等话题页画完
  const active: boolean = useNavOn((p: string) => p === to, here ? to : '');
  if (mini) {
    return (
      <Link to={to} className={`row ${active ? 'on' : ''}`} title={name} aria-label={name} {...intentProps(to)}>
        <TopicLogo n={t.number} tone={tn} />
      </Link>
    );
  }
  return (
    <Link
      to={to}
      className={`a-tp${active ? ' on' : ''}${t.unseen ? ' unseen' : ''}${tn === 'cancelled' || tn === 'idle' ? ' dim' : ''}`}
      title={name}
      aria-label={t.unseen ? `${name}（做完还没看）` : name}
      {...hoverPrefetch(qc, t.key)}
      {...intentProps(to)}
    >
      {/* 夜航 v2：一行一条不折行；T645：行首是话题头像（彩色 T 号，状态点在它右下角），标题左对齐成一条线，行尾不再写 T 号 */}
      <TopicLogo n={t.number} tone={tn} />
      <span className="a-tt">{t.title}</span>
      {t.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
    </Link>
  );
});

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
            <TopicRow key={t.key} t={t} active={t === activeTopic} stopped={stoppedKeys.has(t.key)} />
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
  useEffect(() => {
    const q: string = value.trim();
    const id: number = window.setTimeout(() => {
      if (q) nav(`/search?q=${encodeURIComponent(q)}`, { replace: loc.pathname === '/search' });
    }, 300);
    return () => window.clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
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

/** 「设置」入口上的待审核数（B1）：设置目录里「记忆」「工作空间」两项各自的数（pathsDevices.ts memoryPending、workspacePending），
 *  「设置」上画两者之和；v45 的 memory:index 才有，迁移带来的不算。点「设置」先去记忆、再去工作空间、再去更新（settingsTo） */
function usePending(): { memory: number; workspace: number; total: number } {
  const mem = useMemoryMode();
  const memory: number = mem.mode === 'v43' ? memoryPending(mem.index?.counts) : 0;
  const workspace: number = mem.mode === 'v43' ? workspacePending(mem.index?.counts) : 0;
  return { memory, workspace, total: memory + workspace };
}
/** 「设置」上那个数的说明：记忆待审核几条、工作空间几条建议 */
const pendingWords = (p: { memory: number; workspace: number }): string =>
  [p.memory ? `记忆待审核 ${p.memory} 条` : '', p.workspace ? `工作空间建议 ${p.workspace} 条` : ''].filter(Boolean).join('，');

/** v39：「设置」旁的“有新版本”“更新中”：Covey 认 upgrade 操作才去取版本条目；没有就是空串，什么都不画 */
function useUpgradeMark(): string {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const on: boolean = canDo(ops, 'upgrade');
  const up = useUpgrade(on);
  return on ? upgradeMark(up.data?.data) : '';
}

/** v42：搜索框下的一行：某个来源额度见底或有号要重新登录；Covey 认 quota_refresh 操作才去取条目；没有就是空串，什么都不画 */
function useQuotaCapsule(): string {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const on: boolean = canDo(ops, 'quota_refresh');
  const q = useQuota(on);
  return on ? capsuleOf(q.data?.data) : '';
}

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
  const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !t.project_key || !ids.has(t.project_key)).sort(byRecent);
  const looseHot: SnapshotTopic[] = loose.filter(hot).sort(byNumberDesc);
  const numbered: SnapshotTopic[] = [...looseHot, ...loose.filter((t: SnapshotTopic) => !hot(t) && !!t.number)];
  const unnumbered: SnapshotTopic[] = loose.filter((t: SnapshotTopic) => !hot(t) && !t.number);
  return { topics, logoChars, a, act, stoppedKeys, running, groups, live, old, hot, numbered, unnumbered, looseHot };
}

/** pinned：大厅实验版把这一页的侧栏收成图标栏（T1086，U32），这时不画收起展开按钮：点了大厅也不展开，反倒把别的页的侧栏偏好写成收起 */
const Sidebar: React.FC<{ mini: boolean; pinned?: boolean }> = ({ mini, pinned = false }) => {
  // 记忆、工作空间都不在主导航里，在设置左侧目录（模型下面依次是工作空间、记忆）；两项的待审核数之和挂在左下角「设置」上（B1）
  const pend = usePending();
  const pending: number = pend.total;
  // 鼠标在侧栏里时先画它进来那刻的快照，移出或停着不动几秒再换新的：每秒的同步不让正要点的那行从鼠标底下挪走（sideHold.ts）
  const fresh = useSnapshot().data;
  const hold = useHeld(fresh);
  const data = hold.view;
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
  const capsule: string = useQuotaCapsule();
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
  const { topics, logoChars, a, act, stoppedKeys, running, groups, live, old, hot, numbered, unnumbered, looseHot } = view;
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
        {pinned ? null : <button type="button" aria-label={mini ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!collapsed)} style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--t3)' }}>
          <PanelLeft />
        </button>}
      </div>
      <SideSearch mini={mini} />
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
            topics.filter(hot).sort(byNumberDesc).slice(0, 12).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} mini />)
          ) : (
            <>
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
              <div className="sec a-sech" id="side-topics" title={groups.length ? '不属于专项的话题' : undefined}>
                <span>最近话题 <b className="a-secn">{numbered.length}</b></span>
              </div>
              {numbered.slice(0, shownN).map((t: SnapshotTopic) => (
                <TopicRow key={t.key} t={t} active={isOn(t)} stopped={stoppedKeys.has(t.key)} />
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
                        {unnumbered.slice(0, unShown).map((t: SnapshotTopic) => <TopicRow key={t.key} t={t} active={isOn(t)} />)}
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

/** 妙搭平台在右下角悬浮的“妙搭生成”（@lark-apaas/client-toolkit 的 Watermark，挂在 #root 下、不在 .cv 里）。
 * 应用里关不掉（主人可以在它的菜单里点“不再显示”）：量出它占了多宽、多高。有标签栏的页，标签栏右边让出宽度；
 * 没有标签栏的手机话题页，输入框抬到它上面（不然它正好压在发送键上）；它没了就不让 */
function badgeBox(): { gap: number; lift: number } {
  const w: number = window.innerWidth;
  const h: number = window.innerHeight;
  const els: Element[] = [...document.querySelectorAll('[data-custom-element$="-watermark-mobile"]')];
  for (const [x, y] of [[w - 24, h - 30], [w - 40, h - 40]]) {
    for (const el of document.elementsFromPoint(x, y)) {
      if (el !== document.body && el !== document.documentElement && el.id !== 'root' && !el.closest('.cv')) els.push(el);
    }
  }
  let gap = 0;
  let lift = 0;
  for (const el of els) {
    const r: DOMRect = el.getBoundingClientRect();
    if (r.width > 0 && r.width < w * 0.6 && r.bottom > h - 70 && r.top < h) {
      gap = Math.max(gap, Math.ceil(w - r.left + 6));
      lift = Math.max(lift, Math.ceil(h - r.top + 6));
    }
  }
  return { gap, lift };
}

function usePlatformBadge(): { gap: number; lift: number } {
  const [box, setBox] = useState<{ gap: number; lift: number }>({ gap: 0, lift: 0 });
  useEffect(() => {
    const measure = (): void => {
      const next = badgeBox();
      setBox((cur: { gap: number; lift: number }) => (cur.gap === next.gap && cur.lift === next.lift ? cur : next));
    };
    measure();
    // 它是页面载入、问过平台以后才挂上的，主人点“不再显示”又会拿掉：盯着 #root 的直接子节点
    const root: HTMLElement | null = document.getElementById('root');
    const mo = new MutationObserver(() => window.requestAnimationFrame(measure));
    if (root) mo.observe(root, { childList: true });
    window.addEventListener('resize', measure);
    return () => {
      mo.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, []);
  return box;
}

/** 手机（<1024px）底部标签栏：看板、大厅、专项、话题、设置。专项是专项一览页（/projects），话题是话题页（/topics，T1022：
 *  一整页列全部话题，不再打开侧栏抽屉滚到「最近话题」那一段）。手机上没有侧栏抽屉，导航只在这一排 */
const onBoard = (p: string): boolean => p === '/';
const onHall = (p: string): boolean => p === '/butler';
const onProjects = (p: string): boolean => p === '/projects' || p.startsWith('/projects/');
const onTopics = (p: string): boolean => p === '/topics' || p.startsWith('/topics/') || p === '/search';
const onSettings = (p: string): boolean => p.startsWith('/settings') || p === '/schedules';

/** 底栏：按下就亮（lib/navIntent.ts，不等新页面画完）；也是保活池的入口（切回去瞬切） */
const TabBar: React.FC = () => {
  const gap: number = usePlatformBadge().gap;
  const { data } = useSnapshot();
  const now: number = useTick(60000);
  const { data: tidy } = useTidy();
  // 和看板、侧栏同一个数（projectData.ts asks）；只在快照、整理建议、分钟钟点变了时算（T1081 三期）
  const act: number = useMemo(() => (data ? askSum(askCounts(asks(data, now, tidy))) : 0), [data, now, tidy]);
  const upMark: string = useUpgradeMark();
  const pend = usePending();
  const pending: number = pend.total;
  // 各项自己订阅“按下就亮”（TabBoard 等，useHere），底栏整块不跟着按下、点击重画（T1081 三期）
  return (
    <nav className="nb-tabs" aria-label="主导航" style={gap ? { paddingRight: gap } : undefined}>
      <TabBoard act={act} />
      <TabHall />
      <TabProjects />
      <TabTopics />
      {/* 手机的设置首页是一张列表（T1022）：待审核、有新版本都标在对应那一行上，点「设置」先到列表 */}
      <SettingsTab pending={pending} words={pendingWords(pend)} upMark={upMark} />
    </nav>
  );
};

/* 底栏的各项：各自订阅“按下就亮” */
const TabBoard: React.FC<{ act: number }> = ({ act }) => {
  const on: boolean = useHere(onBoard);
  return (
    <Link to="/" className={on ? 'on' : ''} {...intentProps('/')}>
      <LayoutDashboard />
      <span>看板</span>
      {act ? <em>{act}</em> : null}
    </Link>
  );
};
const TabHall: React.FC = () => {
  const on: boolean = useHere(onHall);
  return (
    <Link to="/butler" className={on ? 'on' : ''} {...intentProps('/butler')}>
      <HallIcon />
      <span>大厅</span>
    </Link>
  );
};
const TabProjects: React.FC = () => {
  const on: boolean = useHere(onProjects);
  return (
    <Link to="/projects" className={on ? 'on' : ''} {...intentProps('/projects')}>
      <FolderOpen />
      <span>专项</span>
    </Link>
  );
};
const TabTopics: React.FC = () => {
  const on: boolean = useHere(onTopics);
  return (
    <Link to="/topics" className={on ? 'on' : ''} {...intentProps('/topics')}>
      <ListTree />
      <span>话题</span>
    </Link>
  );
};
const SettingsTab: React.FC<{ pending: number; words: string; upMark: string }> = ({ pending, words, upMark }) => {
  const on: boolean = useHere(onSettings);
  return (
    <Link to="/settings" className={on ? 'on' : ''} {...intentProps('/settings')}>
      <Settings />
      <span>设置</span>
      {pending ? <em className="wait" title={words} data-testid="tab-settings-pending">{pending}</em> : null}
      {upMark ? <i className={`up-dot${pending ? ' l' : ''}`} aria-label={upMark} /> : null}
    </Link>
  );
};

/** 返回键：站内有上一页就后退（回到你来的那一页、那个滚动位置，像 App 的返回）；从链接直接打开的没有上一页，去页面给的上一级 */
function goBack(nav: ReturnType<typeof useNavigate>, fallback: string): void {
  const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  if (typeof idx === 'number' && idx > 0) nav(-1);
  else nav(fallback);
}

/** 页面头：电脑一行标题；手机是顶栏（汉堡或返回）。expand：手机上点标题区把副标题（专项的目标）展开成几行，再点收起 */
export const Head: React.FC<{
  title: React.ReactNode;
  sub?: React.ReactNode;
  badge?: React.ReactNode;
  right?: React.ReactNode;
  back?: string;
  tags?: React.ReactNode;
  expand?: boolean;
}> = ({ title, sub, badge, right, back, tags, expand }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
  const [full, setFull] = useState<boolean>(false);
  if (desktop) {
    return (
      <div className="hd">
        <div className="ttl">
          <div className="l1">
            {tags}
            <h1>{title}</h1>
            {badge}
          </div>
          {sub ? <div className="goal">{sub}</div> : null}
        </div>
        <span className="sp" />
        {right}
      </div>
    );
  }
  const canExpand: boolean = !!expand && !!sub;
  return (
    <div className={`mtop${canExpand && full ? ' open' : ''}${back ? '' : ' top1'}`}>
      {/* 手机一级页（底部标签栏那几页）顶栏左边不放东西（T1022：导航只在底栏，没有侧栏抽屉）；二级页是返回键 */}
      {back ? (
        <a className="ib" role="button" aria-label="返回" onClick={() => goBack(nav, back)}>
          <ArrowLeft />
        </a>
      ) : null}
      <div
        className={`tt${canExpand ? ' tap' : ''}`}
        role={canExpand ? 'button' : undefined}
        aria-expanded={canExpand ? full : undefined}
        onClick={canExpand ? () => setFull(!full) : undefined}
      >
        <h1>{title}</h1>
        {sub ? (
          <span className="ms">
            <span className="mst">{sub}</span>
            {canExpand ? <ChevronDown className="msc" /> : null}
          </span>
        ) : null}
      </div>
      {badge}
      {right}
    </div>
  );
};

// 两侧栏拖过的宽度（T741）：模块载入时就放上，首屏按记下的宽度画
try {
  showSavedPanes();
} catch {
  /* 没有 DOM */
}

/** 浏览器顶栏、状态栏和页面外沿跟着主题（T1002）：挂上时照当前主题设一次；之后换主题由 store.ts 的 setLight 在两帧后设（不挤在点击那一帧） */
function useChromeColor(): void {
  useEffect(() => applyChrome(getUi().light), []);
}

/** 返回时回到原来的位置（T1002）：记下每次浏览（history 的一条）里主栏滚动区滚到哪，后退、前进回到这一条时还原。
 *  对话区（.feed）自己按话题记（Conversation 的 getScroll），这里不管 */
function useScrollMemory(): void {
  const loc = useLocation();
  const how = useNavigationType();
  const at = useRef<string>(loc.key);
  const mem = useRef<Map<string, { cls: string; top: number }>>(new Map());
  useEffect(() => {
    const on = (e: Event): void => {
      const t: EventTarget | null = e.target;
      if (!(t instanceof HTMLElement) || !t.className || typeof t.className !== 'string') return;
      if (!t.closest('.cv .main') || t.closest('.feed')) return;
      mem.current.set(at.current, { cls: t.className, top: t.scrollTop });
    };
    document.addEventListener('scroll', on, true);
    return () => document.removeEventListener('scroll', on, true);
  }, []);
  useLayoutEffect(() => {
    at.current = loc.key;
    const want = how === 'POP' ? mem.current.get(loc.key) : undefined;
    if (!want) return undefined;
    const sel: string = `.cv .main .${want.cls.trim().split(/\s+/u).map((c: string) => CSS.escape(c)).join('.')}`;
    let tries = 0;
    let id = 0;
    // 列表可能下一帧才画全：最多等 30 帧，够高了就放回去
    const put = (): void => {
      // 保活池里藏着的页（display:none）可能有同样的 class：只认看得见的那个
      const el: HTMLElement | null = [...document.querySelectorAll<HTMLElement>(sel)].find((x: HTMLElement) => x.getClientRects().length > 0) ?? null;
      if (el && (el.scrollHeight - el.clientHeight >= want.top || tries >= 30)) {
        el.scrollTop = want.top;
        return;
      }
      tries += 1;
      if (tries <= 30) id = window.requestAnimationFrame(put);
    };
    put();
    return () => window.cancelAnimationFrame(id);
  }, [loc.key, how]);
}

/** 点了导航、新页面还没出来时主栏顶上那条细进度条（lib/navIntent.ts）：按下就挂上，CSS 里延迟 120 毫秒才显出来（快的导航不闪）；
 *  动画只动 transform，主线程忙着画新页面时由合成线程接着动 */
const NavProgress: React.FC = () => {
  // 点了以后 150 毫秒还没到才挂（navIntent.ts SLOW_MS）：快的切页不插拔这个节点（T1081 三期）
  const on: boolean = useNavIntentStore((st: NavIntent) => st.slow && st.to !== null);
  return on ? <div className="nav-prog" role="progressbar" aria-label="正在打开" /> : null;
};

/** 保活池（lib/keepAlive.tsx）：常来回切的一级页切走只藏起来，切回来瞬切；藏着的页不重画、不轮询、不跑计时。
 *  电脑留看板、大厅两页，手机再加话题列表（底栏常点；专项一览很轻，不占着）。
 *  T1081 三期试过再留最近一个话题页（只一个槽）：手机“再次去回答”就绪反而从约 200 慢到约 300 毫秒（露出藏着的整页要重算 1700 多个节点的样式，
 *  比第 0 帧只画问题卡还慢），还多占约 1000 个 DOM 节点，没留。话题页从路径取 key（topicSlot.ts），以后要再试只需把槽加回这里 */
const KEEP_DESKTOP: readonly KeepSpec[] = [
  { path: '/', match: (p: string) => p === '/', render: () => <Board /> },
  { path: '/butler', match: (p: string) => p === '/butler', render: () => <ButlerPage /> },
];
const KEEP_PHONE: readonly KeepSpec[] = [...KEEP_DESKTOP, { path: '/topics', match: (p: string) => p === '/topics', render: () => <TopicsPage /> }];

/** 电脑侧栏和拖宽的把手：单独订阅“侧栏收起”，收起展开只重画这一块，不带着整个外壳（T1081 二期） */
const SideArea: React.FC = () => {
  const collapsed: boolean = useCollapsed();
  // 大厅实验版（T1086，U32）：席位列占侧栏的位置，大厅这一页侧栏收成图标栏；别的页照旧
  const lab: boolean = useRoomLab();
  const path: string = useLocation().pathname;
  const pinned: boolean = lab && path === '/butler';
  const mini: boolean = collapsed || pinned;
  return (
    <>
      <Sidebar mini={mini} pinned={pinned} />
      {mini ? null : <PaneHandle spec={SIDE_PANE} />}
    </>
  );
};

const Shell: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { isLoading, isError, error, refetch, data } = useSnapshot();
  useSnapshotCache();
  const loc = useLocation();
  const how = useNavigationType();
  // 两阶段导航（lib/navIntent.ts）：链接、看板按钮点了先画高亮，下一帧再用这个 navigate 切页
  const navigate = useNavigate();
  useEffect(() => {
    setNavigator((to: string, o?: NavOpts) => navigate(to, o));
    return () => setNavigator(null);
  }, [navigate]);
  // 外层不滚、不回弹、不缩放（feel.css）只在工作台在时生效：给 <html> 挂 cv-on，卸下时摘掉（登录页没有它，照常能滚）。
  // 以前写 html:has(.cv)：页面里每插一个节点、一份样式表，浏览器都要重新判断它，整页 4000 多个元素跟着重算样式（T1081 三期）
  useLayoutEffect(() => {
    const root: HTMLElement = document.documentElement;
    root.classList.add('cv-on');
    return () => root.classList.remove('cv-on');
  }, []);
  // 到了要去的地方（每次导航都换 key，点了当前这一页也算）：导航的高亮、进度条收起；排着的预取取消（只留正打开的话题）
  useLayoutEffect(() => {
    // 浏览器前进后退（POP）：排着还没执行的那次切页作废，不让它晚到盖掉这次后退（T1120 F3；popstate 监听在 navIntent.ts 也有一道）
    if (how === 'POP') cancelPendingGo();
    settleIntent(loc.pathname);
    abortPrefetch(topicOfPath(loc.pathname));
    // 快照按页分级节拍（话题、大厅慢一点，设置、记忆更慢，cv/snapshotMerge.ts pagePollMs）
    setPollPath(loc.pathname);
  }, [loc.key, loc.pathname, how]);
  // 首屏画出来以后，空闲时先取常去的几页的代码（cv/pages.tsx）
  const ready: boolean = !!data;
  useEffect(() => {
    if (ready) preloadPages();
  }, [ready]);
  // 只看打开网页时的首屏：之后在页面间切换不再重排一轮预热（T870 Wave 3.5 复核）
  const [warmDelay] = useState<number>(() => warmupDelay(loc.pathname));
  useWarmup(warmDelay);
  useMatch('/');
  useChromeColor();
  // 冷启静默期：首份线上快照落地后再过 600 毫秒才放开动画、过渡和 FLIP（lib/bootQuiet.ts）；
  // 最多 3 秒：离线冷启（只有本地缓存、线上快照一直取不到）时不让动画一直关着
  const [booting, setBooting] = useState<boolean>(true);
  const fetched: boolean = !!data && snapshotFetched();
  const bootAt = useRef<number>(0);
  useEffect(() => {
    if (!booting) return undefined;
    if (!bootAt.current) bootAt.current = Date.now();
    const end = (): void => {
      endBootQuiet();
      setBooting(false);
    };
    const t: number = window.setTimeout(end, bootQuietLeft(fetched, bootAt.current, Date.now()));
    return () => window.clearTimeout(t);
  }, [booting, fetched]);
  useScrollMemory();
  // 切页按方向动一下（手机进出二级页左右推、一级页之间淡入；电脑轻轻淡入），手机键盘开着时工作台对齐可视区（pageMotion.ts）
  const pageRef = usePageMotion<HTMLElement>(!desktop);
  useKeyboardFit(!desktop);
  // 不让整页捏合、双击放大（pageMotion.ts）
  useNoZoom();
  // 手机进了话题页（有返回键的二级页）不画底部标签栏（主人定的）：像进了聊天，输入框贴底，返回键回上一级
  const noTabs: boolean = !desktop && loc.pathname.startsWith('/topics/');
  // 页面在后台时常驻动画停下（.bg）。深浅色不在这里订阅（换主题由 store.ts 直接切 .cv 的 class，外壳不重画），画 className 时现读一次
  const [bg, setBg] = useState<boolean>(() => typeof document !== 'undefined' && document.visibilityState === 'hidden');
  useEffect(() => {
    const on = (): void => setBg(document.visibilityState === 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  const cls: string = `cv${getUi().light ? ' light' : ''}${desktop ? '' : ' m'}${noTabs ? ' notabs' : ''}${booting ? ' cv-boot' : ''}${bg ? ' bg' : ''}`;
  // 没有标签栏时平台角标会压在输入框的发送键上：把输入框抬到它上面（feel.css 的 --badge-lift）
  const badge = usePlatformBadge();
  const lift: React.CSSProperties | undefined = noTabs && badge.lift ? ({ '--badge-lift': `${badge.lift}px` } as React.CSSProperties) : undefined;
  if (isLoading) {
    // 首屏骨架按设备画，和成品在同样的位置（T1002）：手机是顶栏 + 几块卡片 + 标签栏，不再先画一条电脑侧栏再整块换掉
    return (
      <div className={cls} data-testid="first-load">
        <div className="app">
          {desktop ? (
            <div className="side" style={{ gap: 12, paddingTop: 16 }}>
              <Skeleton className="h-6 w-24 animate-none" />
              <Skeleton className="h-8 w-full animate-none" />
              <Skeleton className="h-7 w-full animate-none" />
              <Skeleton className="h-7 w-3/4 animate-none" />
            </div>
          ) : null}
          <main className="main">
            <div className={desktop ? 'hd' : 'mtop'}>
              <Skeleton className="h-5 w-24 animate-none" />
            </div>
            <div className="boot">
              <Skeleton className="h-32 w-full animate-none" />
              <Skeleton className="h-20 w-full animate-none" />
              <Skeleton className="h-20 w-full animate-none" />
            </div>
          </main>
          {desktop || noTabs ? null : <nav className="nb-tabs" aria-hidden="true" />}
        </div>
      </div>
    );
  }
  if (isError && !data) {
    return (
      <div className={cls}>
        <div style={{ display: 'grid', placeItems: 'center', height: '100dvh', gap: 12, textAlign: 'center' }}>
          <p style={{ color: 'var(--fail)' }}>{errorText(error)}</p>
          <Button variant="outline" size="sm" onClick={() => refetch()}>
            重试
          </Button>
        </div>
      </div>
    );
  }
  return (
    <div className={cls} style={lift}>
      <div className="app">
        {desktop ? <SideArea /> : null}
        <main className="main" ref={pageRef}>
          <NavProgress />
          <KeepAlivePool specs={desktop ? KEEP_DESKTOP : KEEP_PHONE} location={loc} how={how} fallback={<Outlet />} />
        </main>
        {desktop || noTabs ? null : <TabBar />}
      </div>
    </div>
  );
};

export default Shell;
export { Plus };
