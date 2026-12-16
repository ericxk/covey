/** 手机一级主屏两标签底栏（「首页」+「专项」）：
 *  - 仅在一级页 `/`（首页）与 `/projects`（专项）展示，进入二级全屏页后自动隐藏；
 *  - 仅「首页」保留唯一琥珀待处理角标（actTotal），「专项」不挂重复待处理数字角标；
 *  - 托管水印出现时通过 CSS 在底栏右侧局部让出水印宽度，不设独立底部托槽。 */
import React, { useMemo } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { FolderKanban, Home } from 'lucide-react';
import { useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { useNavOn } from '@client/src/lib/navIntent';
import { computeMobileBoardCounts } from './mobileLobby';
import { useTick } from './ui';
import './m/lobby-history.css';

export interface MobileTabBadges {
  homeAct: number;
  homeText: string;
}

/** 格式化底栏数字角标（超过 99 显示 99+，0 隐藏） */
export function computeTabBadges(homeAct: number): MobileTabBadges {
  const act: number = Math.max(0, homeAct);
  return {
    homeAct: act,
    homeText: act > 99 ? '99+' : act > 0 ? String(act) : '',
  };
}

const MobileTabItem: React.FC<{
  to: string;
  match: (p: string) => boolean;
  label: string;
  icon: React.ReactNode;
  badgeText?: string;
  badgeAria?: string;
  badgeTone?: 'wait' | 'unread';
  testId: string;
  badgeTestId?: string;
}> = ({ to, match, label, icon, badgeText, badgeAria, badgeTone = 'wait', testId, badgeTestId }) => {
  const loc = useLocation();
  const on: boolean = useNavOn(match, loc.pathname);
  return (
    <Link
      to={to}
      className={`m-tab${on ? ' is-on' : ''}`}
      aria-current={on ? 'page' : undefined}
      data-testid={testId}
    >
      <span className="m-tab-ico" aria-hidden="true">{icon}</span>
      <span>{label}</span>
      {badgeText ? (
        <span
          className={`m-tab-badge short${badgeTone === 'unread' ? ' is-unread' : ''}`}
          data-testid={badgeTestId}
          aria-label={badgeAria}
        >
          {badgeText}
        </span>
      ) : null}
    </Link>
  );
};

const isHomePath = (p: string): boolean => p === '/' || p === '/lobby';
const isProjectsPath = (p: string): boolean => p === '/projects';

export const TabBar: React.FC = () => {
  const { data: snap } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const now: number = useTick(30000);

  const badges: MobileTabBadges = useMemo(() => {
    if (!snap) return computeTabBadges(0);
    const c = computeMobileBoardCounts(snap, now, live, tidy);
    return computeTabBadges(c.actTotal);
  }, [snap, now, live, tidy]);

  return (
    <nav className="m-tabbar" aria-label="主导航" data-testid="mobile-tabbar">
      <div className="m-tabbar-inner">
        <MobileTabItem
          to="/"
          match={isHomePath}
          label="首页"
          icon={<Home strokeWidth={1.6} />}
          badgeText={badges.homeText}
          badgeAria={`${badges.homeAct} 项要处理`}
          badgeTone="wait"
          testId="tab-home"
          badgeTestId="badge-home"
        />
        <MobileTabItem
          to="/projects"
          match={isProjectsPath}
          label="专项"
          icon={<FolderKanban strokeWidth={1.6} />}
          testId="tab-projects"
        />
      </div>
    </nav>
  );
};
