/** 手机的底部标签栏（从 Shell.tsx 搬出来，T1171）：看板、大厅、专项、话题、设置，和平台角标让出的高度。 */
import React, { useEffect, useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { FolderOpen, LayoutDashboard, ListTree, Settings } from 'lucide-react';
import { useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { intentProps } from '@client/src/lib/navIntent';
import { useTick } from './ui';
import { askCounts, asks, askSum } from './projectData';
import { HallIcon, useHere, usePending, pendingWords, useUpgradeMark, onBoard, onHall } from './shellNav';
import { hidePhoneTabs } from './pageMotion';

/** 妙搭平台在右下角悬浮的“妙搭生成”（@lark-apaas/client-toolkit 的 Watermark，挂在 #root 下、不在 .cv 里）。
 * 应用里关不掉（用户可以在它的菜单里点“不再显示”）：量出它占了多宽、多高。有标签栏的页，标签栏右边让出宽度；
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

export function usePlatformBadge(): { gap: number; lift: number } {
  const [box, setBox] = useState<{ gap: number; lift: number }>({ gap: 0, lift: 0 });
  useEffect(() => {
    const measure = (): void => {
      const next = badgeBox();
      setBox((cur: { gap: number; lift: number }) => (cur.gap === next.gap && cur.lift === next.lift ? cur : next));
    };
    measure();
    // 它是页面载入、问过平台以后才挂上的，用户点“不再显示”又会拿掉：盯着 #root 的直接子节点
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

const onProjects = (p: string): boolean => p === '/projects' || p.startsWith('/projects/');

const onTopics = (p: string): boolean => p === '/topics' || p.startsWith('/topics/') || p === '/search';

const onSettings = (p: string): boolean => p.startsWith('/settings') || p === '/schedules';

/** 底栏：按下就亮（lib/navIntent.ts，不等新页面画完）；也是保活池的入口（切回去瞬切） */
export const TabBar: React.FC = () => {
  const loc = useLocation();
  const gap: number = usePlatformBadge().gap;
  const { data } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const now: number = useTick(60000);
  const { data: tidy } = useTidy();
  // 和看板、侧栏同一个数（projectData.ts asks），缓存态同样不把可能卡住计入红警角标
  const act: number = useMemo(() => {
    if (!data) return 0;
    const found = asks(data, now, tidy);
    return askSum(askCounts(snapLive ? found : { ...found, stuck: [] }));
  }, [data, now, tidy, snapLive]);
  const upMark: string = useUpgradeMark();
  const pend = usePending();
  const pending: number = pend.total;
  if (hidePhoneTabs(loc.pathname)) return null;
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
      <span>管家</span>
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
