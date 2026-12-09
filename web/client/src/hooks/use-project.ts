import { useQuery, type QueryClient } from '@tanstack/react-query';
import { isCompactSnap } from '@client/src/lib/compactSnap';
import { usePaneActive } from '@client/src/lib/keepAlive';
import type { ProjectDetailResponse, SnapshotProject } from '@shared/api.interface';
import { fetchProject } from '@client/src/api/workbench';
import { KEEP_MS, HOVER_INTENT_MS, quietWhenHidden, touchOnly, projectKey } from './query-shared';
import { enqueuePrefetch } from './use-prefetch';
import { useCompactSnap } from './use-snapshot';

export function useProjectDetail(key: string, enabled = true) {
  // 订阅精简标记（lib/compactSnap.ts）：冷启时它晚于页面挂上置位也会重画、开始取；保活隐藏时暂停且静默
  const compact: boolean = useCompactSnap();
  const live: boolean = usePaneActive();
  return useQuery<ProjectDetailResponse>({ queryKey: projectKey(key), queryFn: () => fetchProject(key), enabled: enabled && live && !!key && compact, staleTime: 10_000, gcTime: KEEP_MS, retry: 1, ...quietWhenHidden(live) });
}

/** 专项带上详情里的记忆和文件（精简快照时）；详情还没到时 loading 为真（右栏先画“载入中”，不误闪“暂无”） */
export function withDetail<P extends Pick<SnapshotProject, 'memory' | 'library'>>(p: P, d: Pick<ProjectDetailResponse, 'memory' | 'library'> | undefined): P {
  return d ? { ...p, memory: d.memory ?? p.memory, library: d.library ?? p.library } : p;
}

export function useProjectFull<P extends Pick<SnapshotProject, 'key' | 'memory' | 'library'>>(p: P): { p: P; loading: boolean } {
  const compact: boolean = useCompactSnap();
  const q = useProjectDetail(p.key);
  return { p: withDetail(p, q.data), loading: compact && !q.data && !q.isError };
}

/** 悬停或键盘选中专项时通过统一预取队列预取详情（精简快照时生效，导航取消时自动撤回未挂载查询） */
export function prefetchProject(qc: QueryClient, key: string): void {
  if (!key || !isCompactSnap()) return;
  const qk = projectKey(key);
  const st = qc.getQueryState(qk);
  if (st?.fetchStatus === 'fetching' || (st?.data && Date.now() - st.dataUpdatedAt < 10_000)) return;
  enqueuePrefetch({
    key: `project:${key}`,
    run: (signal: AbortSignal) => {
      signal.addEventListener('abort', () => {
        const q = qc.getQueryCache().find({ queryKey: qk, exact: true });
        if (q && q.getObserversCount() === 0) void qc.cancelQueries({ queryKey: qk, exact: true });
      }, { once: true });
      return qc.prefetchQuery({
        queryKey: qk,
        queryFn: ({ signal: s }) => fetchProject(key, { intent: 'prefetch', signal: s }),
        staleTime: 10_000,
        gcTime: KEEP_MS,
      });
    },
  });
}

let projTimer = 0;

export function hoverProject(qc: QueryClient, key: string): { onMouseEnter?: () => void; onMouseLeave?: () => void } {
  if (!key || touchOnly()) return {};
  return {
    onMouseEnter: (): void => {
      window.clearTimeout(projTimer);
      projTimer = window.setTimeout(() => {
        prefetchProject(qc, key);
      }, HOVER_INTENT_MS);
    },
    onMouseLeave: (): void => window.clearTimeout(projTimer),
  };
}
