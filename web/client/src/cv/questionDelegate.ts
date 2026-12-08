import type { QuestionView } from '@shared/api.interface';

/** 常规单题（2 个及以上选项且经后端高危闸判定 delegatable === true）才允许显示「交给你定」 */
export function canDelegateQuestion(q: QuestionView | null | undefined): boolean {
  if (!q || q.state !== 'open' || q.delegatable !== true) return false;
  if (q.questions.length !== 1) return false;
  return q.questions[0].options.length >= 2;
}
