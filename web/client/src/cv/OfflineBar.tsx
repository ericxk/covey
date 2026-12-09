import React, { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { WifiOff } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { Dot } from './ui';

/** 浏览器报离线（online / offline 事件） */
function useOnline(): boolean {
  const [on, setOn] = useState<boolean>(() => typeof navigator === 'undefined' || navigator.onLine !== false);
  useEffect(() => {
    const up = (): void => setOn(true);
    const down = (): void => setOn(false);
    window.addEventListener('online', up);
    window.addEventListener('offline', down);
    return () => {
      window.removeEventListener('online', up);
      window.removeEventListener('offline', down);
    };
  }, []);
  return on;
}

/** 连着读不到超过这么久才算“连不上”（偶尔一次没读到不闪提示） */
const DOWN_AFTER_MS = 5000;
/** 冷启本地缓存态超过 250ms 仍未拿到线上快照时，温和提示正在同步（快速响应不闪烁） */
const BOOT_SYNC_DELAY_MS = 250;

const clock = (iso: string | null): string => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
};

/**
 * 顶部状态浮条（不占布局高度，零 CLS）：
 * - 断网或连不上网页服务超过 5 秒时，温和说明当前展示的是何时的数据；
 * - 缓存态（boot）下在没有工作标签栏的页面（手机端、桌面设置页）温和提示“正在同步最新状态…”，不亮红警。
 *   手机上这是唯一一处：看板的页头、结论带和页底不再各写一遍（Board.tsx），这一条浮在页头下面（m/board-settings.css），不压标题、不在右边被截。
 */
export const OfflineBar: React.FC = () => {
  const online: boolean = useOnline();
  const desktop: boolean = useIsDesktop();
  const loc = useLocation();
  const { isError, data } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const at: string | null = useSyncedAt();
  const isAppRoute: boolean = loc.pathname.startsWith('/apps/');
  const showBootSync: boolean = !desktop || loc.pathname.startsWith('/settings');
  const failing: boolean = isError && !!data;
  const [late, setLate] = useState<boolean>(false);
  useEffect(() => {
    if (!failing) {
      setLate(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setLate(true), DOWN_AFTER_MS);
    return () => window.clearTimeout(id);
  }, [failing]);

  const bootWaiting: boolean = showBootSync && online && !late && tier === 'boot' && !!data;
  const [syncShown, setSyncShown] = useState<boolean>(false);
  useEffect(() => {
    if (!bootWaiting) {
      setSyncShown(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setSyncShown(true), BOOT_SYNC_DELAY_MS);
    return () => window.clearTimeout(id);
  }, [bootWaiting]);

  if (!online || late) {
    const when: string = clock(at);
    return (
      <div className="cv-offline" role="status" aria-live="polite" data-testid="offline-bar">
        <WifiOff size={14} aria-hidden="true" />
        <span>{online ? '连不上网页服务' : '网络断了'}：页面上是{when ? ` ${when} ` : '上次'}的数据，{online ? '连上后' : '网络恢复后'}自动更新。</span>
      </div>
    );
  }
  if (!syncShown) return null;
  return (
    <div className={`cv-offline cv-syncing${isAppRoute ? ' in-app' : ''}`} role="status" aria-live="polite" data-testid="boot-sync-bar">
      <Dot tone="running" />
      <span>正在同步最新状态…</span>
    </div>
  );
};
