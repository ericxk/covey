/**
 * 任务列表页（AllTopicsPage）纯筛选与排序逻辑：
 * - 按前端实时推导的 tone 筛选（主进程离线时列表状态依然准确）；
 * - 支持 T 号直搜、标题/摘要关键词搜索与状态分段统计。
 */
import type { ToneKey, TopicEntity } from '@v2/shared';

export type TaskStatusFilter =
  | 'all'
  | 'waiting'
  | 'running'
  | 'queued'
  | 'stopped'
  | 'done'
  | 'cancelled';

export interface TasksFilterState {
  query: string;
  status: TaskStatusFilter;
}

export interface TaskStatusCounts {
  all: number;
  waiting: number;
  running: number;
  queued: number;
  stopped: number;
  done: number;
  cancelled: number;
}

export function countTopicTones(
  topics: readonly TopicEntity[],
  resolveTone: (topic: TopicEntity) => ToneKey,
): TaskStatusCounts {
  const counts: TaskStatusCounts = {
    all: topics.length,
    waiting: 0,
    running: 0,
    queued: 0,
    stopped: 0,
    done: 0,
    cancelled: 0,
  };
  for (const topic of topics) {
    const tone = resolveTone(topic);
    if (tone === 'waiting') counts.waiting += 1;
    else if (tone === 'running') counts.running += 1;
    else if (tone === 'queued') counts.queued += 1;
    else if (tone === 'stopped' || tone === 'stuck') counts.stopped += 1;
    else if (tone === 'done' || tone === 'result') counts.done += 1;
    else if (tone === 'cancelled') counts.cancelled += 1;
  }
  return counts;
}

export function filterTasksList(
  topics: readonly TopicEntity[],
  resolveTone: (topic: TopicEntity) => ToneKey,
  filter: TasksFilterState,
): TopicEntity[] {
  const q = filter.query.trim().toLowerCase();
  const numQuery = /^t?(\d+)$/iu.exec(q);

  return topics.filter((topic) => {
    const tone = resolveTone(topic);
    if (filter.status !== 'all') {
      if (filter.status === 'stopped') {
        if (tone !== 'stopped' && tone !== 'stuck') return false;
      } else if (filter.status === 'done') {
        if (tone !== 'done' && tone !== 'result') return false;
      } else if (tone !== filter.status) {
        return false;
      }
    }

    if (!q) return true;
    if (numQuery && topic.number === Number(numQuery[1])) return true;
    if (topic.number !== null && `t${topic.number}`.includes(q)) return true;
    if (topic.title.toLowerCase().includes(q)) return true;
    if (topic.summary && topic.summary.toLowerCase().includes(q)) return true;
    return false;
  });
}
