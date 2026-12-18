/**
 * 插件面板槽前端状态仓库（Zustand）与单包 LRU 内存缓存：
 * - 按话题记录上次选中的面板、手机端面板抽屉开关与各面板已读 seq 水位；
 * - 内存按 `${pluginId}:${panelId}:${sha256}` 缓存已核验单包（最多 16 份），切话题与切页签秒开无闪屏。
 */
import { create } from 'zustand';
import type { PanelBundleResponse } from '@shared/api.interface';
import type { PanelKeyRef } from './panelModel';

export interface PanelHostHolder {
  holderId: string;
  layout: 'rail' | 'split' | 'sheet';
}

export interface PanelStoreState {
  activePanelByTopic: Record<string, PanelKeyRef>;
  mobileOpenByTopic: Record<string, boolean>;
  seenSeqByPanel: Record<string, number>;
  activeHosts: Record<string, PanelHostHolder>;
  turnFilterByPanel: Record<string, string>;
}

export const usePanelStore = create<PanelStoreState>(() => ({
  activePanelByTopic: {},
  mobileOpenByTopic: {},
  seenSeqByPanel: {},
  activeHosts: {},
  turnFilterByPanel: {},
}));

export function panelInstanceKey(topicKey: string, pluginId: string, panelId: string): string {
  return `${topicKey}:${pluginId}:${panelId}`;
}

/** 写入或清除面板深链携带的轮次过滤（按话题+面板隔离存储，避免 ?turn= 留在 URL 导致对话反复跳回旧轮） */
export function setPanelTurnFilter(topicKey: string, pluginId: string, panelId: string, turnKey: string): void {
  if (!topicKey || !pluginId || !panelId) return;
  const key: string = panelInstanceKey(topicKey, pluginId, panelId);
  const nextTurn: string = turnKey.trim();
  const prev: string | undefined = usePanelStore.getState().turnFilterByPanel[key];
  if (!nextTurn) {
    if (prev === undefined) return;
    usePanelStore.setState((s: PanelStoreState) => {
      const next = { ...s.turnFilterByPanel };
      delete next[key];
      return { turnFilterByPanel: next };
    });
    return;
  }
  if (prev === nextTurn) return;
  usePanelStore.setState((s: PanelStoreState) => ({
    turnFilterByPanel: { ...s.turnFilterByPanel, [key]: nextTurn },
  }));
}

/** 关闭或切离话题面板时清掉该话题下全部面板轮次过滤 */
export function clearPanelTurnFiltersForTopic(topicKey: string): void {
  if (!topicKey) return;
  const prefix = `${topicKey}:`;
  const cur = usePanelStore.getState().turnFilterByPanel;
  const hasAny = Object.keys(cur).some((k: string) => k.startsWith(prefix));
  if (!hasAny) return;
  usePanelStore.setState((s: PanelStoreState) => {
    const next: Record<string, string> = {};
    for (const [k, v] of Object.entries(s.turnFilterByPanel)) {
      if (!k.startsWith(prefix)) next[k] = v;
    }
    return { turnFilterByPanel: next };
  });
}

export function usePanelTurnFilter(topicKey: string, pluginId: string, panelId: string): string {
  const key: string = topicKey && pluginId && panelId ? panelInstanceKey(topicKey, pluginId, panelId) : '';
  return usePanelStore((s: PanelStoreState) => (key ? (s.turnFilterByPanel[key] ?? '') : ''));
}

/** 登记面板单实例宿主占用：分屏窗格（split）优先于右侧栏/抽屉，避免同一面板同时挂两个 iframe 与双流 */
export function claimPanelHost(key: string, holderId: string, layout: 'rail' | 'split' | 'sheet'): void {
  if (!key || !holderId) return;
  const cur: PanelHostHolder | undefined = usePanelStore.getState().activeHosts[key];
  if (cur?.holderId === holderId && cur.layout === layout) return;
  if (cur && cur.holderId !== holderId && cur.layout === 'split' && layout !== 'split') return;
  usePanelStore.setState((s: PanelStoreState) => ({
    activeHosts: { ...s.activeHosts, [key]: { holderId, layout } },
  }));
}

export function releasePanelHost(key: string, holderId: string): void {
  if (!key || !holderId) return;
  const cur: PanelHostHolder | undefined = usePanelStore.getState().activeHosts[key];
  if (!cur || cur.holderId !== holderId) return;
  usePanelStore.setState((s: PanelStoreState) => {
    const next = { ...s.activeHosts };
    delete next[key];
    return { activeHosts: next };
  });
}

export function usePanelHostHolder(key: string): PanelHostHolder | null {
  return usePanelStore((s: PanelStoreState) => (key ? (s.activeHosts[key] ?? null) : null));
}

export function setActivePanelForTopic(topicKey: string, panel: PanelKeyRef): void {
  if (!topicKey) return;
  const cur: PanelKeyRef | undefined = usePanelStore.getState().activePanelByTopic[topicKey];
  if (cur?.pluginId === panel.pluginId && cur?.panelId === panel.panelId) return;
  usePanelStore.setState((s: PanelStoreState) => ({
    activePanelByTopic: { ...s.activePanelByTopic, [topicKey]: panel },
  }));
}

export function useActivePanelForTopic(topicKey: string): PanelKeyRef | null {
  return usePanelStore((s: PanelStoreState) => (topicKey ? (s.activePanelByTopic[topicKey] ?? null) : null));
}

export function setMobilePanelOpen(topicKey: string, open: boolean): void {
  if (!topicKey) return;
  const cur = Boolean(usePanelStore.getState().mobileOpenByTopic[topicKey]);
  if (cur === open) return;
  usePanelStore.setState((s: PanelStoreState) => ({
    mobileOpenByTopic: { ...s.mobileOpenByTopic, [topicKey]: open },
  }));
}

export function toggleMobilePanelOpen(topicKey: string): boolean {
  if (!topicKey) return false;
  const next = !usePanelStore.getState().mobileOpenByTopic[topicKey];
  setMobilePanelOpen(topicKey, next);
  return next;
}

export function useMobilePanelOpen(topicKey: string): boolean {
  return usePanelStore((s: PanelStoreState) => Boolean(topicKey && s.mobileOpenByTopic[topicKey]));
}

export function markPanelSeqSeen(topicKey: string, pluginId: string, panelId: string, seq: number): void {
  if (!topicKey || !pluginId || !panelId || !Number.isFinite(seq) || seq <= 0) return;
  const key = `${topicKey}:${pluginId}:${panelId}`;
  const prev: number = usePanelStore.getState().seenSeqByPanel[key] ?? 0;
  if (seq <= prev) return;
  usePanelStore.setState((s: PanelStoreState) => ({
    seenSeqByPanel: { ...s.seenSeqByPanel, [key]: seq },
  }));
}

export function usePanelSeenMap(): Readonly<Record<string, number>> {
  return usePanelStore((s: PanelStoreState) => s.seenSeqByPanel);
}

/* ---------- 面板单包 LRU 缓存（按 sha256 强绑定，零跨版本串台） ---------- */

const BUNDLE_CACHE_MAX = 16;
const bundleCache = new Map<string, PanelBundleResponse>();

function bundleCacheKey(pluginId: string, panelId: string, sha256: string): string {
  return `${pluginId}:${panelId}:${sha256}`;
}

export function getCachedPanelBundle(
  pluginId: string,
  panelId: string,
  sha256: string,
): PanelBundleResponse | undefined {
  if (!sha256) return undefined;
  const key: string = bundleCacheKey(pluginId, panelId, sha256);
  const hit: PanelBundleResponse | undefined = bundleCache.get(key);
  if (!hit) return undefined;
  bundleCache.delete(key);
  bundleCache.set(key, hit);
  return hit;
}

export function setCachedPanelBundle(bundle: PanelBundleResponse): void {
  if (!bundle.plugin_id || !bundle.panel_id || !bundle.sha256) return;
  const key: string = bundleCacheKey(bundle.plugin_id, bundle.panel_id, bundle.sha256);
  bundleCache.delete(key);
  bundleCache.set(key, bundle);
  while (bundleCache.size > BUNDLE_CACHE_MAX) {
    const oldest: string | undefined = bundleCache.keys().next().value;
    if (oldest === undefined) break;
    bundleCache.delete(oldest);
  }
}

export function clearPanelBundleCache(): void {
  bundleCache.clear();
}

export function resetPanelStoreForTest(): void {
  clearPanelBundleCache();
  usePanelStore.setState({
    activePanelByTopic: {},
    mobileOpenByTopic: {},
    seenSeqByPanel: {},
    activeHosts: {},
    turnFilterByPanel: {},
  });
}
