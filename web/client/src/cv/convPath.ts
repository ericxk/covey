/* 会话与更早话题的路由路径构造，供 quickSwitch.ts 与 historySearch.ts 共用（避免循环引用）。 */
import type { TopicKind } from '@shared/api.interface';

/** 一个会话的地址：管家在大厅，负责人在专项页的「对话」，其余是话题页；seq 定位到那一轮 */
export function convPath(kind: TopicKind, key: string, projectKey: string | null, seq: number | null = null): string {
  const at: string = seq !== null ? `?seq=${seq}` : '';
  if (kind === 'butler') return `/butler${at}`;
  if (kind === 'lead' && projectKey) return `/projects/${encodeURIComponent(projectKey)}/chat${at}`;
  return `/topics/${encodeURIComponent(key)}${at}`;
}

/** 更早话题的地址：直接进话题页，由话题页自动载入对话 */
export const archivePath = (key: string): string => `/topics/${encodeURIComponent(key)}`;
