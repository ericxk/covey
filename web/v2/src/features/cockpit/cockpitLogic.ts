/**
 * 方案 A 驾驶舱与全部话题列表纯逻辑：
 * - 在手话题三段分组（待你处理 / 在做 / 待你继续，已读不消失）；
 * - 3 天自动沉降 5 条豁免红线与「明天自动沉降」提前预警；
 * - 全部话题多维筛选与手动分组头像配色/图标表。
 */
import type { TopicDeskEntity, TopicEntity } from '@v2/shared';
import type { TopicExtraDetail } from '../runtime/types';

export type DeskBucketKey = 'action' | 'running' | 'continue';

export interface BucketedDeskTopics {
  action: readonly TopicEntity[];
  running: readonly TopicEntity[];
  continue: readonly TopicEntity[];
}

export const AUTO_SETTLE_WARN_SEC = 48 * 3600;
export const AUTO_SETTLE_LIMIT_SEC = 72 * 3600;

export const GROUP_AVATAR_COLORS = [
  '#0F766E',
  '#0369A1',
  '#4F46E5',
  '#6D28D9',
  '#A16207',
  '#C2410C',
  '#15803D',
  '#475569',
] as const;

export const GROUP_AVATAR_ICONS = [
  { key: 'folder', label: '文件夹' },
  { key: 'layers', label: '分层' },
  { key: 'bookmark', label: '书签' },
  { key: 'compass', label: '罗盘' },
  { key: 'briefcase', label: '公文包' },
  { key: 'tag', label: '标签' },
  { key: 'inbox', label: '收件箱' },
  { key: 'sparkles', label: '灵感' },
] as const;

/** 将在手话题分为三段：待你处理 → 在做 → 待你继续（已读但未结案仍保留在手）。 */
export function bucketDeskTopics(topics: readonly TopicEntity[]): BucketedDeskTopics {
  const action: TopicEntity[] = [];
  const running: TopicEntity[] = [];
  const cont: TopicEntity[] = [];

  for (const t of topics) {
    if (t.tone === 'waiting' || t.tone === 'stopped' || t.tone === 'stuck') {
      action.push(t);
    } else if (t.tone === 'running' || t.tone === 'queued') {
      running.push(t);
    } else {
      cont.push(t);
    }
  }
  return { action, running, continue: cont };
}

/**
 * 判断在手话题是否临近 3 天自动沉降（标“明天自动沉降”）：
 * 严格守住 5 条豁免红线：置顶、未读、待处理/运行中、有活跃回看/长命令、归属手动分组。
 */
export function isNearAutoSettle(
  topic: TopicEntity,
  opts: {
    extra?: TopicExtraDetail;
    inManualGroup?: boolean;
    hasActiveWatcher?: boolean;
    nowSec?: number;
  } = {},
): boolean {
  if (topic.pinned_at !== null && topic.pinned_at > 0) return false;
  if (topic.unread) return false;
  if (
    topic.tone === 'waiting' ||
    topic.tone === 'stopped' ||
    topic.tone === 'stuck' ||
    topic.tone === 'running' ||
    topic.tone === 'queued'
  ) {
    return false;
  }
  if (opts.inManualGroup || opts.hasActiveWatcher) return false;

  const now = opts.nowSec ?? Math.floor(Date.now() / 1000);
  const idleSince = opts.extra?.idleSinceSec ?? topic.updated_at;
  const idleDuration = Math.max(0, now - idleSince);
  return idleDuration >= AUTO_SETTLE_WARN_SEC && idleDuration < AUTO_SETTLE_LIMIT_SEC;
}

export type TopicStatusFilter = 'all' | 'waiting' | 'stopped' | 'running' | 'result' | 'done';
export type TopicDeskFilter = 'all' | 'desk' | 'lead' | 'closed';

export interface TopicsFilterState {
  query: string;
  status: TopicStatusFilter;
  desk: TopicDeskFilter;
}

export function filterTopicsList(
  topics: readonly TopicEntity[],
  getDesk: (topicId: string) => TopicDeskEntity | undefined,
  filter: TopicsFilterState,
): TopicEntity[] {
  const q = filter.query.trim().toLowerCase();
  const numQuery = /^t?(\d+)$/iu.exec(q);

  return topics.filter((topic) => {
    if (filter.status !== 'all') {
      if (filter.status === 'stopped') {
        if (topic.tone !== 'stopped' && topic.tone !== 'stuck') return false;
      } else if (filter.status === 'running') {
        if (topic.tone !== 'running' && topic.tone !== 'queued') return false;
      } else if (topic.tone !== filter.status) {
        return false;
      }
    }

    const desk = getDesk(topic.id);
    const isClosed = desk ? desk.closed : topic.dismissed;
    const isInDesk = desk ? desk.in_desk && !desk.closed : !topic.dismissed && topic.custody === 'owner';

    if (filter.desk === 'desk' && !isInDesk) return false;
    if (filter.desk === 'lead' && topic.custody !== 'lead') return false;
    if (filter.desk === 'closed' && !isClosed) return false;

    if (!q) return true;
    if (numQuery && topic.number === Number(numQuery[1])) return true;
    if (topic.number !== null && `t${topic.number}`.includes(q)) return true;
    if (topic.title.toLowerCase().includes(q)) return true;
    if (topic.summary && topic.summary.toLowerCase().includes(q)) return true;
    return false;
  });
}
