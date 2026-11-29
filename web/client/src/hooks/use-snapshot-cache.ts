import { useEffect, useRef } from 'react';
import { useQueryClient, type Query, type QueryClient } from '@tanstack/react-query';
import type { RoomResponse, SnapshotResponse } from '@shared/api.interface';
import { bootWho, dropBoot, clearStored, save, settle, siteOf, SNAP_DEBOUNCE_MS, storeNow, whoOf } from '@client/src/cv/snapCache';
import { ROOM_KEY, SNAPSHOT_KEY, useMe } from './use-workbench';

/**
 * 首屏本地快照的写和管（T992，cv/snapCache.ts 讲规矩）：挂在 Shell 上一份。
 * - /api/me 回来：身份和冷启动时读的不一样就撤掉画出来的快照（重取）；一样才开始写。身份没验过之前不写。
 * - 快照、大厅有新数据：去抖 350 ms 写（数据没变不写）；切到后台、关页面时马上写一次。
 * - /api/me 回 401、403（退出登录、会话失效）：整份清掉。
 */
export function useSnapshotCache(): void {
  const qc: QueryClient = useQueryClient();
  const me = useMe();
  const who: string | null = me.data ? whoOf(me.data) : null;
  const whoRef = useRef<string | null>(null);
  const status: number | undefined = (me.error as { response?: { status?: number } } | null)?.response?.status;

  useEffect(() => {
    if (!who) return;
    if (settle(storeNow(), who, bootWho())) {
      dropBoot();
      void qc.resetQueries({ queryKey: SNAPSHOT_KEY });
      void qc.resetQueries({ queryKey: ROOM_KEY });
    }
    whoRef.current = who;
  }, [who, qc]);

  useEffect(() => {
    if (status !== 401 && status !== 403) return;
    whoRef.current = null;
    dropBoot();
    clearStored();
  }, [status]);

  useEffect(() => {
    const cache = qc.getQueryCache();
    let timer: number | undefined;
    let lastSnap: unknown = null;
    let lastRoom: unknown = null;
    const flush = (): void => {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = undefined;
      const w: string | null = whoRef.current;
      const sq: Query | undefined = cache.find({ queryKey: SNAPSHOT_KEY });
      if (!w || !sq || sq.state.dataUpdateCount === 0) return;
      const snap = sq.state.data as SnapshotResponse | undefined;
      const rq: Query | undefined = cache.find({ queryKey: ROOM_KEY });
      const room = (rq?.state.data as RoomResponse | undefined) ?? null;
      if (!snap || (snap === lastSnap && room === lastRoom)) return;
      lastSnap = snap;
      lastRoom = room;
      save(storeNow(), siteOf(window.location), w, snap, room, sq.state.dataUpdatedAt, rq?.state.dataUpdatedAt ?? 0);
    };
    const sched = (): void => {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = window.setTimeout(flush, SNAP_DEBOUNCE_MS);
    };
    const off = cache.subscribe((ev) => {
      const k: unknown = ev.query.queryKey[0];
      if ((k === SNAPSHOT_KEY[0] || k === ROOM_KEY[0]) && ev.type === 'updated' && ev.action.type === 'success') sched();
    });
    const onHide = (): void => {
      if (document.visibilityState === 'hidden') flush();
    };
    document.addEventListener('visibilitychange', onHide);
    window.addEventListener('pagehide', flush);
    return () => {
      off();
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('pagehide', flush);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [qc]);
}
