/**
 * Covey v2 状态词表与 12 色话题身份色计算（对齐 docs/glossary.md 与 covey/core/look.py，零旧前端依赖）。
 */

export type ToneKey =
  | 'waiting'
  | 'stopped'
  | 'stuck'
  | 'result'
  | 'running'
  | 'queued'
  | 'done'
  | 'cancelled'
  | 'idle';

export type ToneGroup = 'act' | 'tell' | 'back';

export interface StateLook {
  word: string;
  heading: string;
  group: ToneGroup;
  tone: 'neutral' | 'brand' | 'ok' | 'warn' | 'err';
}

export const STATE_LOOK: Record<ToneKey, StateLook> = {
  waiting: { word: '等你', heading: '等你', group: 'act', tone: 'warn' },
  stopped: { word: '停住了', heading: '停住了', group: 'act', tone: 'err' },
  stuck: { word: '可能卡住', heading: '可能卡住', group: 'act', tone: 'warn' },
  result: { word: '有结果', heading: '有结果没看', group: 'tell', tone: 'ok' },
  running: { word: '在做', heading: '在做', group: 'back', tone: 'brand' },
  queued: { word: '排队', heading: '排队', group: 'back', tone: 'neutral' },
  done: { word: '做完', heading: '做完', group: 'back', tone: 'neutral' },
  cancelled: { word: '已停止', heading: '已停止', group: 'back', tone: 'neutral' },
  idle: { word: '空闲', heading: '空闲', group: 'back', tone: 'neutral' },
};

export const TOPIC_COLORS: readonly string[] = [
  '#BE185D',
  '#C2410C',
  '#A16207',
  '#4D7C0F',
  '#15803D',
  '#0F766E',
  '#0369A1',
  '#1D4ED8',
  '#4F46E5',
  '#6D28D9',
  '#A21CAF',
  '#475569',
];

export const TOPIC_STEP = 5 as const;

/** 话题身份色索引（0..11）；没有有效正整数号码时返回 -1。 */
export function topicIndex(number: number | null | undefined): number {
  if (typeof number !== 'number' || !Number.isFinite(number) || number < 1) return -1;
  return (Math.trunc(number) * TOPIC_STEP) % TOPIC_COLORS.length;
}

/** 话题身份实心色；没有有效号码时返回 null。 */
export function topicColor(number: number | null | undefined): string | null {
  const index = topicIndex(number);
  return index < 0 ? null : TOPIC_COLORS[index] ?? null;
}
