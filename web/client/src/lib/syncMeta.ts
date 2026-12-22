/* 同步时刻单独放（T1081 syncMetaStore）：快照响应里的 synced_at 每推一批就变，以前留在快照缓存里，快照顶层对象跟着每次换新，
 * 所有用快照的组件（含每段 Markdown）跟着重画。现在取快照时剥出来放这里，只有看它的“同步点”“已同步”订阅。 */
import { useSyncExternalStore } from 'react';
import { create } from 'zustand';

interface SyncMeta {
  /** 服务端最后一次收到 Covey 推送的时刻（ISO 串）；还没同步过是 null */
  syncedAt: string | null;
  /** 本页最近一次从服务端成功拉回快照的本机时刻（毫秒，0 表示尚未拉回） */
  snapshotUpdatedAt: number;
}

const SNAP_UPDATED_NOTIFY_MS = 5000;

const useSyncMetaStore = create<SyncMeta>(() => ({ syncedAt: null, snapshotUpdatedAt: 0 }));

/** 记下这次响应的同步时刻：没带（undefined，比如 unchanged 的短回执）不动，一样也不动 */
export function setSyncedAt(v: string | null | undefined): void {
  if (v === undefined) return;
  if (useSyncMetaStore.getState().syncedAt !== v) useSyncMetaStore.setState({ syncedAt: v });
}

/** 记下本页成功拉回快照的本机时刻（毫秒，按 5 秒粒度节流通知，避免每秒轮询惊动订阅组件） */
export function setSnapshotUpdatedAt(at: number = Date.now()): void {
  if (!Number.isFinite(at) || at <= 0) return;
  const prev: number = useSyncMetaStore.getState().snapshotUpdatedAt;
  if (prev === 0 || at - prev >= SNAP_UPDATED_NOTIFY_MS) {
    useSyncMetaStore.setState({ snapshotUpdatedAt: at });
  }
}

export const getSyncedAt = (): string | null => useSyncMetaStore.getState().syncedAt;

export const getSnapshotUpdatedAt = (): number => useSyncMetaStore.getState().snapshotUpdatedAt;

/** 订阅同步时刻变化：仅在服务端推来新 synced_at 时回调 */
export function subscribeSyncedAt(fn: (syncedAt: string | null) => void): () => void {
  let prev: string | null = useSyncMetaStore.getState().syncedAt;
  return useSyncMetaStore.subscribe((state: SyncMeta) => {
    if (state.syncedAt === prev) return;
    prev = state.syncedAt;
    fn(state.syncedAt);
  });
}

function subscribeSnapshotUpdatedAt(fn: () => void): () => void {
  let prev: number = useSyncMetaStore.getState().snapshotUpdatedAt;
  return useSyncMetaStore.subscribe((state: SyncMeta) => {
    if (state.snapshotUpdatedAt === prev) return;
    prev = state.snapshotUpdatedAt;
    fn();
  });
}

const NOOP_UNSUB = (): void => undefined;
const NOOP_SUB = (): (() => void) => NOOP_UNSUB;
const NULL_SYNCED = (): null => null;
const ZERO_UPDATED = (): number => 0;

/** 最后同步时刻（只有它变了才重画；enabled=false 时零订阅，供历史轮次复用） */
export const useSyncedAt = (enabled = true): string | null =>
  useSyncExternalStore(enabled ? subscribeSyncedAt : NOOP_SUB, enabled ? getSyncedAt : NULL_SYNCED, NULL_SYNCED);

/** 最近一次从线上成功取到快照的本机时刻（毫秒；enabled=false 时零订阅） */
export const useSnapshotUpdatedAt = (enabled = true): number =>
  useSyncExternalStore(
    enabled ? subscribeSnapshotUpdatedAt : NOOP_SUB,
    enabled ? getSnapshotUpdatedAt : ZERO_UPDATED,
    ZERO_UPDATED,
  );
