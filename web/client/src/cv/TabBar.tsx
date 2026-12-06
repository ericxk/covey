/** 手机端方向 B 双态切换圆钮（彻底取消常驻 5-Tab 底栏）：
 *  - 对话页（管家 / 专项负责人 / 普通话题 / 新话题草稿）：嵌在 Composer 左端 44×44 槽位；
 *  - 非对话浏览页（看板 / 专项简报 / 记忆 / 话题列表 / 搜索 / 设置等）：左下角固定 48×48 白瓷毛玻璃悬浮圆钮，
 *    与右下角平台浮标净空 >= 228px，快速下滚超 120px 轻隐，上滑、到底或点中即刻复原。
 *  右上角挂等你+停住计数角标（超 99 写 99+；两者为 0 但有卡住时退为 8px 橙点；全 0 隐藏）。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { PanelLeft } from 'lucide-react';
import type { SnapshotResponse } from '@shared/api.interface';
import { useSettings, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { askCounts, asks, leadOf } from './projectData';
import { useTick } from './ui';
import { toggleSwitcher, useSwitcherOpen } from './m/switcherStore';

export interface SwitchBadgeState {
  /** waiting + stopped 紧急计数 */
  count: number;
  /** 紧急数为 0 但有 stuck 时显示 8px 橙点 */
  dotOnly: boolean;
  /** 供角标显示的短文案（99+ 封顶） */
  text: string;
}

/** 根据当前手机路由判断页面底部是否存在对话输入框（有则用输入左嵌圆钮，否则显示左下悬浮圆钮） */
export function isPhoneChatRoute(
  pathname: string,
  opts?: {
    hasButler?: boolean;
    hasLaunch?: boolean;
    hasProjectLead?: (projectKey: string) => boolean;
    search?: string;
    hasTopic?: (topicKey: string) => boolean;
  },
): boolean {
  if (pathname === '/butler') return opts?.hasButler !== false;
  const tm: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(pathname);
  if (tm) {
    if (opts?.search && new URLSearchParams(opts.search).get('fetch') === '1' && opts.hasTopic) {
      try {
        if (!opts.hasTopic(decodeURIComponent(tm[1]))) return false;
      } catch {
        return false;
      }
    }
    return true;
  }
  if (pathname === '/new') return opts?.hasLaunch !== false;
  const pm: RegExpMatchArray | null = /^\/projects\/([^/]+)(\/.*)?$/u.exec(pathname);
  if (pm) {
    const rest: string = pm[2] ?? '';
    if (rest.startsWith('/brief') || rest.startsWith('/rail') || rest.startsWith('/memory')) return false;
    try {
      const key: string = decodeURIComponent(pm[1]);
      return opts?.hasProjectLead ? opts.hasProjectLead(key) : true;
    } catch {
      return false;
    }
  }
  return false;
}

/** 计算切换圆钮右上角角标：waiting + stopped 优先显示数字，两者为 0 且有 stuck 退 8px 橙点，全 0 隐藏 */
export function computeSwitchBadge(waitingCount: number, stoppedCount: number, stuckCount: number): SwitchBadgeState {
  const count: number = Math.max(0, waitingCount) + Math.max(0, stoppedCount);
  if (count > 0) {
    return { count, dotOnly: false, text: count > 99 ? '99+' : String(count) };
  }
  return { count: 0, dotOnly: stuckCount > 0, text: '' };
}

export function useSwitchBadge(): SwitchBadgeState {
  const { data } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const now: number = useTick(60000);
  const { data: tidy } = useTidy();
  return useMemo(() => {
    if (!data) return { count: 0, dotOnly: false, text: '' };
    const found = asks(data, now, tidy);
    const c = askCounts(snapLive ? found : { ...found, stuck: [] });
    return computeSwitchBadge(c.waiting, c.stopped, c.stuck);
  }, [data, now, tidy, snapLive]);
}

const DIM_SCROLL_PX = 120;
const SHOW_UP_PX = 16;

/** 快速下滚超过 120px 轻隐，轻微上滑、到底或切页即刻复原 */
function useFloatDim(active: boolean, routeKey: string): [boolean, () => void] {
  const [dim, setDim] = useState<boolean>(false);
  const anchorRef = useRef<{ el: HTMLElement | null; downFrom: number; lastTop: number }>({ el: null, downFrom: 0, lastTop: 0 });

  useEffect(() => {
    setDim(false);
    anchorRef.current = { el: null, downFrom: 0, lastTop: 0 };
  }, [routeKey, active]);

  useEffect(() => {
    if (!active) return undefined;
    const onScroll = (e: Event): void => {
      const t: EventTarget | null = e.target;
      if (!(t instanceof HTMLElement)) return;
      if (!t.closest('.cv.m .main') || t.closest('.m-sheet')) return;
      const top: number = t.scrollTop;
      const atBottom: boolean = t.scrollHeight - top - t.clientHeight <= 32;
      if (top <= 16 || atBottom) {
        anchorRef.current = { el: t, downFrom: top, lastTop: top };
        setDim(false);
        return;
      }
      const st = anchorRef.current;
      if (st.el !== t) {
        anchorRef.current = { el: t, downFrom: top, lastTop: top };
        return;
      }
      if (top < st.lastTop) {
        if (st.lastTop - top >= SHOW_UP_PX) {
          setDim(false);
          st.downFrom = top;
        }
        st.lastTop = top;
        return;
      }
      if (top > st.lastTop) {
        if (top - st.downFrom >= DIM_SCROLL_PX) setDim(true);
        st.lastTop = top;
      }
    };
    document.addEventListener('scroll', onScroll, { capture: true, passive: true });
    return () => document.removeEventListener('scroll', onScroll, true);
  }, [active]);

  return [dim, () => setDim(false)];
}

export const SwitchButton: React.FC<{ variant: 'inline' | 'float' }> = ({ variant }) => {
  const loc = useLocation();
  const open: boolean = useSwitcherOpen();
  const badge: SwitchBadgeState = useSwitchBadge();
  const [dim, restore] = useFloatDim(variant === 'float', loc.pathname + loc.search);
  const label: string = badge.count > 0
    ? `打开工作区切换面板（${badge.count} 项待处理）`
    : badge.dotOnly
      ? '打开工作区切换面板（有任务可能卡住）'
      : '打开工作区切换面板';

  return (
    <button
      type="button"
      className={`sw-btn ${variant}${variant === 'float' && dim && !open ? ' is-dim' : ''}`}
      aria-label={label}
      aria-haspopup="dialog"
      aria-expanded={open}
      data-testid={variant === 'inline' ? 'phone-switch-inline' : 'phone-switch-float'}
      onClick={() => {
        restore();
        toggleSwitcher();
      }}
    >
      <PanelLeft aria-hidden="true" />
      {badge.count > 0 ? (
        <em className="sw-badge" data-testid="phone-switch-badge">{badge.text}</em>
      ) : badge.dotOnly ? (
        <i className="sw-badge dot-only" aria-hidden="true" data-testid="phone-switch-dot" />
      ) : null}
    </button>
  );
};

/** 仅在 /new 路由读取 settings.launch，避免其他手机页冷启抢发 /api/settings 与 10 秒轮询 */
const NewRouteTabBar: React.FC = () => {
  const hasLaunch: boolean = Boolean(useSettings().data?.data?.launch);
  return hasLaunch ? null : <SwitchButton variant="float" />;
};

/** 手机端导航壳部件：非对话浏览页渲染左下角 48×48 白瓷毛玻璃悬浮切换圆钮（对话页由 Composer 左端内嵌圆钮承担） */
export const TabBar: React.FC = () => {
  const loc = useLocation();
  const { data: snap } = useSnapshot();
  const inChat: boolean = useMemo(
    () =>
      isPhoneChatRoute(loc.pathname, {
        hasButler: snap ? Boolean(snap.butler_key) : true,
        hasLaunch: true,
        search: loc.search,
        hasTopic: (key: string): boolean => (snap ? (snap as SnapshotResponse).topics.some((t) => t.key === key) : true),
        hasProjectLead: (key: string): boolean => {
          if (!snap) return true;
          const p = (snap as SnapshotResponse).projects.find((x) => x.key === key);
          return p ? Boolean(leadOf(snap, p)) : false;
        },
      }),
    [loc.pathname, loc.search, snap],
  );
  if (loc.pathname === '/new') return <NewRouteTabBar />;
  if (inChat) return null;
  return <SwitchButton variant="float" />;
};
