/** 手机的底部标签栏（从 Shell.tsx 搬出来，T1171）：看板、大厅、专项、话题、设置。有返回键的二级页不画它（Shell.tsx、pageMotion.ts 的 hidePhoneTabs）。
 *  右下角的平台浮标不再让：以前把五项挤到左边 286px，用户点掉浮标之前一直歪着；浮标点一下就能永久关掉（platformBadge.ts） */
import React, { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { FolderOpen, LayoutDashboard, ListTree, Settings } from 'lucide-react';
import { useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { intentProps } from '@client/src/lib/navIntent';
import { useTick } from './ui';
import { askCounts, asks, askSum } from './projectData';
import { HallIcon, useHere, usePending, pendingWords, useUpgradeMark, onBoard, onHall } from './shellNav';

const onProjects = (p: string): boolean => p === '/projects' || p.startsWith('/projects/');

const onTopics = (p: string): boolean => p === '/topics' || p.startsWith('/topics/') || p === '/search';

const onSettings = (p: string): boolean => p.startsWith('/settings') || p === '/schedules';

/** 底栏：按下就亮（lib/navIntent.ts，不等新页面画完）；也是保活池的入口（切回去瞬切） */
export const TabBar: React.FC = () => {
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
  // 各项自己订阅“按下就亮”（TabBoard 等，useHere），底栏整块不跟着按下、点击重画（T1081 三期）
  return (
    <nav className="nb-tabs" aria-label="主导航">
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
