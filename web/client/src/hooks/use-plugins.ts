/**
 * 插件中心数据钩子（独立文件，与 use-settings-data 分开维护）：
 * 仅在 Bridge 声明 plugin_op 时启用；静止 10 秒轮询，有安装/升级/回滚/卸载操作时 2.5 秒轮询，
 * 服务端回报内存水位降级（X-Covey-Degraded）时退避到 4 秒。
 */
import { useQuery } from '@tanstack/react-query';
import type { PluginDetailResponse, PluginIndexResponse } from '@shared/api.interface';
import { fetchPluginDetail, fetchPluginsIndex, getServerDegraded } from '@client/src/api/workbench';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { KEEP_MS, quietWhenHidden } from './query-shared';

export const PLUGINS_INDEX_KEY = ['plugins', 'index'] as const;
export const pluginDetailKey = (id: string) => ['plugins', 'item', id] as const;

export const usePluginsIndex = (enabled = true, poll = true) => {
  const active: boolean = usePaneActive();
  return useQuery<PluginIndexResponse | null>({
    queryKey: PLUGINS_INDEX_KEY,
    queryFn: fetchPluginsIndex,
    enabled,
    staleTime: poll ? 10_000 : 60_000,
    refetchOnWindowFocus: false,
    ...quietWhenHidden(active),
    refetchInterval: poll
      ? (q): number => {
          const running: boolean = (q.state.data?.data.active_ops ?? []).some((op) => op.state === 'running');
          if (running) return getServerDegraded() === 'ok' ? 2500 : 4000;
          return 10_000;
        }
      : false,
    gcTime: KEEP_MS,
    retry: 1,
  });
};

export const usePluginDetail = (id: string | undefined, enabled = true) => {
  const active: boolean = usePaneActive();
  return useQuery<PluginDetailResponse | null>({
    queryKey: pluginDetailKey(id ?? ''),
    queryFn: () => fetchPluginDetail(id ?? ''),
    enabled: enabled && !!id,
    staleTime: 10_000,
    refetchOnWindowFocus: false,
    ...quietWhenHidden(active),
    gcTime: KEEP_MS,
    retry: 1,
  });
};
