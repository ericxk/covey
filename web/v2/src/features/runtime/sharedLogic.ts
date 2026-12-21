/**
 * 纯函数共享单一入口（零 React / TSX 依赖，Node 单测可直接导入）：
 * 收拢状态点颜色表、在手/结案判定与正整数任务编号解析。
 */
import type { TopicDeskEntity, TopicEntity } from '@v2/shared';
import { isTopicInDesk } from '@v2/store';

const EMPTY_DESK_MAP: ReadonlyMap<string, TopicDeskEntity> = new Map();

/** 全站统一状态圆点配色（与 shell/LeftTree.tsx 保持单一权威口径）。 */
export const TOPIC_STATUS_DOT: Record<string, string> = {
  waiting: 'bg-warn',
  stopped: 'bg-err',
  stuck: 'bg-warn',
  result: 'bg-ok',
  running: 'bg-brand',
  queued: 'bg-ink-3',
  done: 'bg-ink-3',
  cancelled: 'bg-ink-3',
  idle: 'bg-line-strong',
};

export function getTopicStatusDotClass(tone: string | undefined | null): string {
  if (tone && Object.hasOwn(TOPIC_STATUS_DOT, tone)) {
    return TOPIC_STATUS_DOT[tone];
  }
  return 'bg-line-strong';
}

/** 统一结案判定：有 topic_desk 时以 desk.closed 为准，否则回退 topic.dismissed。 */
export function isTopicClosed(
  topic: Pick<TopicEntity, 'dismissed'> | undefined | null,
  desk: Pick<TopicDeskEntity, 'closed'> | undefined | null,
): boolean {
  if (desk) return desk.closed;
  return Boolean(topic?.dismissed);
}

/** 统一在手判定：直接委托 @v2/store 权威实现 isTopicInDesk。 */
export function isTopicInDeskView(
  topic: TopicEntity,
  desk: TopicDeskEntity | undefined,
): boolean {
  return isTopicInDesk(topic, EMPTY_DESK_MAP, () => desk);
}

/** 校验并规范化正整数任务编号（匹配后端 web_ops.py 对 job_id / target_job_id 的纯数字要求）。 */
export function parsePositiveJobId(raw: string | number | undefined | null): string | null {
  if (typeof raw === 'number') {
    if (Number.isSafeInteger(raw) && raw > 0) return String(raw);
    return null;
  }
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (/^[1-9]\d*$/u.test(trimmed)) return trimmed;
  return null;
}

/** 统一判断话题 ID 是否属于管家作用域（同时兼容字面量 'butler' 与真实 32 位 hex butler_topic_id）。 */
export function isButlerTopicId(
  topicId: string | null | undefined,
  butlerTopicId?: string | null,
): boolean {
  const tid = topicId?.trim();
  if (!tid) return false;
  if (tid === 'butler') return true;
  const realId = butlerTopicId?.trim();
  return Boolean(realId && tid === realId);
}
