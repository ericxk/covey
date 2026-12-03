import React, { useEffect, useState } from 'react';
import { WifiOff } from 'lucide-react';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { useSyncedAt } from '@client/src/lib/syncMeta';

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

const clock = (iso: string | null): string => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
};

/**
 * 断网、连不上网页服务时页面顶上的一条（T1253，product-polish 原则 2、4：状态随时看得见）：说清现在看到的是几点的数据、什么时候会好。
 * 浏览器报离线马上出；有数据但快照接连读不到超过 5 秒也出；恢复了就收起。
 */
export const OfflineBar: React.FC = () => {
  const online: boolean = useOnline();
  const { isError, data } = useSnapshot();
  const at: string | null = useSyncedAt();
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
  if (online && !late) return null;
  const when: string = clock(at);
  return (
    <div className="cv-offline" role="status" aria-live="polite" data-testid="offline-bar">
      <WifiOff size={14} aria-hidden="true" />
      <span>{online ? '连不上网页服务' : '网络断了'}：页面上是{when ? ` ${when} ` : '上次'}的数据，{online ? '连上后' : '网络恢复后'}自动更新。</span>
    </div>
  );
};
