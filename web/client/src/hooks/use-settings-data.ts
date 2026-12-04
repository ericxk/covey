import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query';
import type {
  SettingsResponse,
  TidyResponse,
  MainMemoryResponse,
  UpgradeResponse,
  QuotaResponse,
  MemoryIndex,
  MemoryKeyResponse,
  SchedulesResponse,
  DiscussionsResponse,
  DiscussionResponse,
  BatonChain,
} from '@shared/api.interface';
import { fetchSettings, fetchTidy, fetchMemory, fetchMemoryKey, fetchUpgrade, fetchQuota, fetchSchedules, fetchDiscussions, fetchDiscussion } from '@client/src/api/workbench';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { KEEP_MS, quietWhenHidden } from './query-shared';

/** 辅助查询（设置、整理建议、记忆索引、额度、版本、周期任务）：30 秒内算新鲜、切回窗口不重取（写操作回执后由 opTrack 主动取），
 *  藏在保活池里的页不收通知（T1081 二期：以前切回看板一下连发三四个） */
const AUX = { staleTime: 30_000, refetchOnWindowFocus: false } as const;

const useAux = (): { staleTime: number; refetchOnWindowFocus: false; notifyOnChangeProps?: [] } => ({ ...AUX, ...quietWhenHidden(usePaneActive()) });

export const SETTINGS_KEY = ['settings'] as const;

/** v7 设置页：打开时每 10 秒拉一次；改完另外隔 1.5 秒、4 秒各拉一次（见 Settings.tsx） */
export const useSettings = () =>
  useQuery<SettingsResponse | null>({
    queryKey: SETTINGS_KEY,
    queryFn: fetchSettings,
    refetchInterval: 10000,
    gcTime: KEEP_MS,
    ...useAux(),
  });

export const TIDY_KEY = ['tidy'] as const;

export const MEMORY_KEY = ['memory'] as const;

/** v16 整理专项的建议：看板上每 10 秒拉一次；点完按钮另外隔 1.5 秒、4 秒各拉一次（见 Tidy.tsx） */
export const useTidy = () =>
  useQuery<TidyResponse>({ queryKey: TIDY_KEY, queryFn: fetchTidy, refetchInterval: 10000, gcTime: KEEP_MS, ...useAux() });

// compat(v37 旧记忆页，L1)：Covey 没推 memory:index 时退回旧键 memory、画旧的设置页「记忆」MainMemory；retire when 在用的 Covey 都报到数据约定 ≥ v43（docs/compat.md 版本握手），再预告一个版本后删
/** v37：主记忆（设置页「记忆」）；改了以后 Covey 回执之前就推，页面收到 done 再取一次。
 *  enabled（v43）：收到了 memory:index 就不再取旧键（侧栏、记忆中心都只认新键） */
export const useMemory = (enabled = true) =>
  useQuery<MainMemoryResponse | null>({ queryKey: MEMORY_KEY, queryFn: fetchMemory, enabled, refetchInterval: 30000, staleTime: 3000, gcTime: KEEP_MS });

/** v43：记忆中心的小键 memory:index（总数、待审核角标、各键 rev、体检、⌘K 标题表）。侧栏只轮询它，15 秒一次；
 *  旧服务端不认 ?key= 时回的是 v37 的 memory，version 不是 43 就当没有（页面退回 v37）。查询键挂在 MEMORY_KEY 下，
 *  memory_edit 回执后的取数（opTrack.pullPlan 的 memory）连它和下面各键一起重取 */
export const MEMORY_INDEX_KEY = ['memory', 'memory:index'] as const;

const indexOf = async (): Promise<MemoryKeyResponse<MemoryIndex> | null> => {
  const r = await fetchMemoryKey<MemoryIndex>('memory:index');
  const v: unknown = r?.data ? (r.data as { version?: unknown }).version : undefined;
  return r && r.data && typeof v === 'number' && v >= 43 && Array.isArray(r.data.scopes) ? r : null;  // v43 起（v45 是一页式）
};

export const useMemoryIndex = (enabled = true) =>
  useQuery<MemoryKeyResponse<MemoryIndex> | null>({ queryKey: MEMORY_INDEX_KEY, queryFn: indexOf, enabled, refetchInterval: 15000, gcTime: KEEP_MS, retry: 1, ...useAux() });

// compat(v37 旧记忆页，L1)：Covey 没推 memory:index 时退回旧键 memory、画旧的设置页「记忆」MainMemory；retire when 在用的 Covey 都报到数据约定 ≥ v43（docs/compat.md 版本握手），再预告一个版本后删
/** v43 还是 v37：先取 memory:index，取到了（version 43 或更新，v45 是一页式）就是记忆页；取过了没有才退回取旧键 memory（v37 的设置页「记忆」）。
 *  mode：v43 记忆中心、v37 旧页、off 记忆关着或都没推、loading 还在判断 */
export type MemoryMode = 'v43' | 'v37' | 'off' | 'loading';

export function useMemoryMode(): { mode: MemoryMode; index: MemoryIndex | null } {
  const idx = useMemoryIndex();
  const fallback: boolean = idx.isFetched && !idx.data;
  const old = useMemory(fallback);
  const index: MemoryIndex | null = idx.data?.data ?? null;
  const mode: MemoryMode = index
    ? (index.on ? 'v43' : 'off')
    : !fallback ? 'loading'
      : old.data?.data?.on ? 'v37' : old.isLoading ? 'loading' : 'off';
  return { mode, index };
}

/** v43：记忆中心的一个数据键，按 memory:index.revs 里它的 rev 取：rev 没变就用缓存，不再取（Bridge 那头 rev 没变也不推）。
 *  key 或 rev 是空的不取（index 里没有这个键）；换 rev 时先留着上一份，免得列表闪一下 */
export const useMemoryKey = <T,>(key: string | null, rev: string | undefined) =>
  useQuery<MemoryKeyResponse<T> | null>({
    queryKey: ['memory', key ?? '', rev ?? ''],
    queryFn: () => fetchMemoryKey<T>(key ?? ''),
    enabled: !!key && !!rev,
    staleTime: Infinity,
    gcTime: KEEP_MS,
    retry: 1,
    placeholderData: keepPreviousData,
  });

export const UPGRADE_KEY = ['upgrade'] as const;

/** v39：版本与更新。只在 Covey 认 upgrade 操作（settings.ops）时取：在查、在升级时每 3 秒，其余每分钟 */
export const useUpgrade = (enabled = true) =>
  useQuery<UpgradeResponse | null>({
    queryKey: UPGRADE_KEY,
    queryFn: fetchUpgrade,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.running || q.state.data?.data.checking ? 3000 : 60000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

export const QUOTA_KEY = ['quota'] as const;

/** v42：账号与额度。只在 Covey 认 quota_refresh 操作（settings.ops）时取：在重读时每 3 秒，其余每 30 秒（Covey 每分钟写一次快照） */
export const useQuota = (enabled = true) =>
  useQuery<QuotaResponse | null>({
    queryKey: QUOTA_KEY,
    queryFn: fetchQuota,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.refresh.busy ? 3000 : 30000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

export const SCHEDULES_KEY = ['schedules'] as const;

/** v48：周期任务。只在 Covey 认 schedule_save 操作（settings.ops）时取：有一条上一次还在做时每 5 秒（看它做完），其余每 30 秒（下一次、最近几次随到点变） */
export const useSchedules = (enabled = true) =>
  useQuery<SchedulesResponse | null>({
    queryKey: SCHEDULES_KEY,
    queryFn: fetchSchedules,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.items.some((x) => x.running) ? 5000 : 30000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

/** v66：讨论组。列表和每个讨论组的时间线都挂在这个前缀下，discuss_* 回执后（opTrack.pullPlan 的 discussions）一起重取开着的那几份 */
export const DISCUSSIONS_KEY = ['discussions'] as const;
export const discussionKey = (id: string): readonly ['discussions', string] => ['discussions', id];

/** 接力还在走（在跑、在等）：这时勤取，看每一段接上 */
const chainLive = (c: BatonChain | null | undefined): boolean => !!c && (c.state === 'running' || c.state === 'waiting');

/** v66：讨论组列表（含大厅的接力）。只在讨论组或接力开着（设置快照 discussions.on / baton）时取：有接力在走时每 3 秒，其余每 15 秒 */
export const useDiscussions = (enabled = true) =>
  useQuery<DiscussionsResponse | null>({
    queryKey: DISCUSSIONS_KEY,
    queryFn: fetchDiscussions,
    enabled,
    refetchInterval: (q): number => {
      const d = q.state.data?.data;
      return d && (d.items.some((x) => chainLive(x.baton)) || d.room.chains.some(chainLive)) ? 3000 : 15000;
    },
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

/** v66：一个讨论组的时间线。打开讨论组页时取：有接力在走时每 2 秒（成员一位接一位回），其余每 6 秒 */
export const useDiscussion = (id: string, enabled = true) =>
  useQuery<DiscussionResponse | null>({
    queryKey: discussionKey(id),
    queryFn: () => fetchDiscussion(id),
    enabled: enabled && !!id,
    refetchInterval: (q): number => (q.state.data?.data.chains.some(chainLive) ? 2000 : 6000),
    staleTime: 1500,
    refetchOnWindowFocus: false,
    gcTime: KEEP_MS,
    retry: 1,
  });

export const HOME_FILES_KEY = ['home-files'] as const;

/** v43：一次取几个记忆键（记忆中心用，键数随专项多少变，所以用 useQueries）。返回 键 → data（没取到是 undefined）和还有没有在取的 */
export function useMemoryKeys(keys: readonly { key: string; rev: string }[]): { data: Record<string, unknown>; loading: boolean; stale: boolean } {
  const res = useQueries({
    queries: keys.map((k: { key: string; rev: string }) => ({
      queryKey: ['memory', k.key, k.rev],
      queryFn: () => fetchMemoryKey(k.key),
      staleTime: Infinity,
      gcTime: KEEP_MS,
      retry: 1,
      // 键按名字排好序，同一位置换 rev 时先留着上一份（列表不闪）
      placeholderData: keepPreviousData,
    })),
  });
  const data: Record<string, unknown> = {};
  keys.forEach((k: { key: string; rev: string }, i: number) => {
    const d = res[i]?.data?.data;
    if (d !== undefined) data[k.key] = d;
  });
  // stale：有的键换了 rev、新的还在路上，data 里那一份是上一版（keepPreviousData）。记忆画布这时不并快照（T1000）
  return { data, loading: res.some((r) => r.isLoading), stale: res.some((r) => r.isPlaceholderData) };
}

/** 这个 Covey 认的网页操作（v34 settings.ops）；旧 Covey 是 undefined */
export function useWebOps(): readonly string[] | undefined {
  return useSettings().data?.data?.ops;
}
