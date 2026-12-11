/**
 * 插件市场目录共享缓存（5 分钟新鲜度窗口 + 在途去重 + 序号防乱序覆写）：
 * - 供 Settings 左栏全局搜索与 PluginsTab 共用，确保从任意设置页签搜索时能按需拉取市场插件目录，
 *   点进插件页后直接复用缓存不发重复请求；
 * - 5 分钟只决定下次进入或搜索时是否后台重拉，绝不在渲染期清空已有列表；
 * - 清缓存只把新鲜度时间归零，刷新或安装后保留旧列表直到新数据回来再替换；
 * - 每次请求递增序号，避免强制重拉与旧在途请求互相覆盖。
 */
import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { PluginCatalogResult } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp } from '../sendOp';

export const CATALOG_CACHE_MS = 5 * 60 * 1000;

interface CatalogStoreState {
  data: PluginCatalogResult | null;
  at: number;
  loading: boolean;
  error: string;
}

let state: CatalogStoreState = {
  data: null,
  at: 0,
  loading: false,
  error: '',
};
let reqSeq = 0;
let inFlight: { seq: number; promise: Promise<PluginCatalogResult | null> } | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const fn of listeners) fn();
}

function setState(patch: Partial<CatalogStoreState>): void {
  state = { ...state, ...patch };
  emit();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): CatalogStoreState {
  return state;
}

/** 仅标旧缓存时间，保留已有目录直到新数据回来再替换，避免刷新期间或重拉失败时列表清空 */
export function clearPluginCatalogCache(): void {
  if (state.at !== 0) setState({ at: 0 });
}

export function fetchPluginCatalog(qc: QueryClient, force = false): Promise<PluginCatalogResult | null> {
  if (!force && state.data !== null && state.at > 0 && Date.now() - state.at < CATALOG_CACHE_MS) {
    return Promise.resolve(state.data);
  }
  if (!force && inFlight) {
    return inFlight.promise;
  }
  const seq: number = ++reqSeq;
  setState({ loading: true, error: '' });
  const req: Promise<PluginCatalogResult | null> = sendOp(
    { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'catalog_fetch' } },
    qc,
    undefined,
    undefined,
    25_000,
  )
    .then((res) => {
      if (seq !== reqSeq) return state.data;
      if (res.phase !== 'done' || !res.data) {
        setState({ loading: false, error: res.message || '市场目录暂时没拉到，稍后点重试' });
        return null;
      }
      const data = res.data as PluginCatalogResult;
      setState({ data, at: Date.now(), loading: false, error: '' });
      return data;
    })
    .catch(() => {
      if (seq !== reqSeq) return state.data;
      setState({ loading: false, error: '市场目录暂时没拉到，稍后点重试' });
      return null;
    })
    .finally(() => {
      if (inFlight?.seq === seq) inFlight = null;
    });
  inFlight = { seq, promise: req };
  return req;
}

export function usePluginCatalog(supported: boolean, active: boolean): {
  catalog: PluginCatalogResult | null;
  loading: boolean;
  error: string;
  fetchCatalog: (force: boolean) => Promise<PluginCatalogResult | null>;
  clearCache: () => void;
} {
  const qc = useQueryClient();
  const snap = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

  const fetchCatalog = useCallback(
    (force: boolean): Promise<PluginCatalogResult | null> => {
      if (!supported) return Promise.resolve(null);
      return fetchPluginCatalog(qc, force);
    },
    [supported, qc],
  );

  useEffect(() => {
    if (!supported || !active) return;
    void fetchPluginCatalog(qc, false);
  }, [supported, active, qc]);

  return {
    catalog: snap.data,
    loading: snap.loading,
    error: snap.error,
    fetchCatalog,
    clearCache: clearPluginCatalogCache,
  };
}
