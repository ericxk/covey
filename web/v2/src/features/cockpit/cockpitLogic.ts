/**
 * 方案 A 驾驶舱与全部话题列表纯逻辑：
 * - 在手话题三段分组（待你处理 / 在做 / 待你继续，已读不消失）；
 * - 3 天自动沉降 5 条豁免红线与「明天自动沉降」提前预警；
 * - 专项 4 态筛选、7 天空闲收起豁免、基于 pending_questions 的待决置顶与 50 上限单一校验入口；
 * - 全部话题多维筛选（复用唯一 in_desk / closed 判定）与手动分组头像表。
 */
import type { ProjectEntity, TopicDeskEntity, TopicEntity } from '@v2/shared';
import { isTopicClosed, isTopicInDeskView } from '../runtime/sharedLogic';
import type { TopicExtraDetail } from '../runtime/types';

export type DeskBucketKey = 'action' | 'running' | 'continue';

export interface BucketedDeskTopics {
  action: readonly TopicEntity[];
  running: readonly TopicEntity[];
  continue: readonly TopicEntity[];
}

export const AUTO_SETTLE_WARN_SEC = 48 * 3600;
export const AUTO_SETTLE_LIMIT_SEC = 72 * 3600;
export const PROJECT_ARCHIVE_EXEMPT_SEC = 7 * 86_400;
export const MAX_ACTIVE_PROJECTS = 50 as const;
export const GROUP_CREATE_TOPICS_MAX = 20 as const;
export const GROUP_TITLE_MAX_CHARS = 40 as const;
export const TOPIC_TITLE_MAX_CHARS = 40 as const;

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

export type ProjectStatusFilter = 'active' | 'paused' | 'finished' | 'archived';

/** 判断专项是否满足 7 天收起豁免红线（有待拍板问题、有在跑任务、或近 7 天活跃）。 */
export function isProjectArchiveExempt(
  project: ProjectEntity,
  opts: { hasPendingQuestion?: boolean; nowSec?: number } = {},
): boolean {
  if (opts.hasPendingQuestion || project.pending_count > 0 || project.running_count > 0) {
    return true;
  }
  const now = opts.nowSec ?? Math.floor(Date.now() / 1000);
  return Math.max(0, now - project.updated_at) < PROJECT_ARCHIVE_EXEMPT_SEC;
}

/**
 * 驾驶舱专项 4 态筛选与排序：
 * - 严格按 statusFilter 过滤，绝不把已收起（archived）或已收尾（finished）混入默认活跃区；
 * - 唯一例外：真实 pending_questions 中仍有待拍板问题的专项始终保留并置顶，同时满足 7 天豁免期内的专项不会漏显；
 * - 排序优先级：hasPendingQuestion（实表）降序 -> pending_count 降序 -> updated_at 降序 -> id 升序。
 */
export function filterAndSortCockpitProjects(
  projects: readonly ProjectEntity[],
  pendingQuestionProjectIds: ReadonlySet<string>,
  opts: { statusFilter?: ProjectStatusFilter; nowSec?: number } = {},
): ProjectEntity[] {
  const statusFilter = opts.statusFilter ?? 'active';

  const filtered = projects.filter((p) => {
    if (p.mode !== 'project') return false;
    const hasPending = pendingQuestionProjectIds.has(p.id);
    if (statusFilter === 'active') {
      if (p.status === 'active') return true;
      // 有未决问题卡的专项绝不被隐藏，确保用户不错过拍板
      if (hasPending) return true;
      // 7 天空闲收起豁免红线：仍在 7 天活跃期或有在跑/待决任务的已收起专项保留在活跃区，不漏看
      if (
        p.status === 'archived' &&
        isProjectArchiveExempt(p, { hasPendingQuestion: hasPending, nowSec: opts.nowSec })
      ) {
        return true;
      }
      return false;
    }
    return p.status === statusFilter;
  });

  return filtered.sort((a, b) => {
    const aPending = pendingQuestionProjectIds.has(a.id) ? 1 : 0;
    const bPending = pendingQuestionProjectIds.has(b.id) ? 1 : 0;
    if (aPending !== bPending) return bPending - aPending;
    if (a.pending_count !== b.pending_count) return b.pending_count - a.pending_count;
    if (a.updated_at !== b.updated_at) return b.updated_at - a.updated_at;
    return a.id.localeCompare(b.id);
  });
}

/** 单一入口：校验 50 个活跃专项上限（创建专项、分组开启负责人、恢复已收起/暂停专项共用；自身已活跃幂等豁免）。 */
export function checkActiveProjectCap(
  projects: readonly ProjectEntity[],
  targetProjectId?: string | null,
): { ok: boolean; activeCount: number; alreadyActive: boolean; error?: string } {
  let activeCount = 0;
  let alreadyActive = false;
  for (const p of projects) {
    if (p.mode === 'project' && p.status === 'active') {
      activeCount += 1;
      if (targetProjectId && p.id === targetProjectId) {
        alreadyActive = true;
      }
    }
  }
  if (alreadyActive) {
    return { ok: true, activeCount, alreadyActive: true };
  }
  if (activeCount >= MAX_ACTIVE_PROJECTS) {
    return {
      ok: false,
      activeCount,
      alreadyActive: false,
      error: `活跃专项已达上限（${activeCount}/${MAX_ACTIVE_PROJECTS}），请先收起或降为分组后再开启负责人。`,
    };
  }
  return { ok: true, activeCount, alreadyActive: false };
}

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
    const closed = isTopicClosed(topic, desk);
    const inDesk = isTopicInDeskView(topic, desk);

    if (filter.desk === 'desk' && !inDesk) return false;
    if (filter.desk === 'lead' && topic.custody !== 'lead') return false;
    if (filter.desk === 'closed' && !closed) return false;

    if (!q) return true;
    if (numQuery && topic.number === Number(numQuery[1])) return true;
    if (topic.number !== null && `t${topic.number}`.includes(q)) return true;
    if (topic.title.toLowerCase().includes(q)) return true;
    if (topic.summary && topic.summary.toLowerCase().includes(q)) return true;
    return false;
  });
}
