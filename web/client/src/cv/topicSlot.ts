/* 话题页的保活槽和“去回答”第 0 帧（T1081 三期）用到的纯函数；单测在 scripts/sensitivity.test.mjs */
import type { QuestionView } from '@shared/api.interface';

/** 一个路径是不是话题页（/topics/<key>，不含话题列表 /topics）：保活池里最近一个话题槽认它 */
export const isTopicPath = (pathname: string): boolean => /^\/topics\/[^/]+$/u.test(pathname);

/** 话题 key 从路径里取（不用 useParams）：话题页在保活池里，藏着时路由已经换到别处，useParams 会跟着变成空；
 *  保活池给它的位置是它离开时的那一个（冻住），按位置取才稳 */
export function topicKeyOf(pathname: string): string {
  const m: RegExpExecArray | null = /^\/topics\/([^/]+)/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

/** 这个话题有没有开着的题（快照里的，不等轮次接口）：有就第 0 帧先画问题卡 */
export const hasOpenAsk = (questions: readonly Pick<QuestionView, 'topic_key' | 'state'>[] | undefined, key: string): boolean =>
  !!key && !!questions?.some((q) => q.topic_key === key && q.state === 'open');
