/**
 * 插件市场目录共享缓存（5 分钟内存缓存 + 在途去重）：
 * 供 Settings 左栏全局搜索与 PluginsTab 共用，确保从任意设置页签搜索时能按需拉取市场插件目录，
 * 点进插件页后直接复用缓存不发重复请求。
 */
import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { PluginCatalogResult } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp } from '../sendOp';

const CATALOG_CACHE_MS = 5 * 60 * 1000;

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
let inFlight: Promise<PluginCatalogResult | null> | null = null;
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

export function clearPluginCatalogCache(): void {
  setState({ data: null, at: 0 });
}

export function fetchPluginCatalog(qc: QueryClient, force = false): Promise<PluginCatalogResult | null> {
  if (!force && state.data && Date.now() - state.at < CATALOG_CACHE_MS) {
    return Promise.resolve(state.data);
  }
  if (!force && inFlight) {
    return inFlight;
  }
  setState({ loading: true, error: '' });
  const req: Promise<PluginCatalogResult | null> = sendOp(
    { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'catalog_fetch' } },
    qc,
    undefined,
    undefined,
    25_000,
  )
    .then((res) => {
      if (res.phase !== 'done' || !res.data) {
        setState({ loading: false, error: res.message || '市场目录暂时没拉到，稍后点重试' });
        return null;
      }
      const data = res.data as PluginCatalogResult;
      setState({ data, at: Date.now(), loading: false, error: '' });
      return data;
    })
    .catch(() => {
      setState({ loading: false, error: '市场目录暂时没拉到，稍后点重试' });
      return null;
    })
    .finally(() => {
      if (inFlight === req) inFlight = null;
    });
  inFlight = req;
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

  const validData: PluginCatalogResult | null = snap.data && (snap.at === 0 || Date.now() - snap.at < CATALOG_CACHE_MS)
    ? snap.data
    : null;

  return {
    catalog: validData,
    loading: snap.loading,
    error: snap.error,
    fetchCatalog,
    clearCache: clearPluginCatalogCache,
  };
}
