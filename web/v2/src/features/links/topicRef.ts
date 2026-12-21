/**
 * 话题编号（T 号）文本解析、点击目标识别与 5 级问题出处解析纯函数。
 */

export const MAX_TOPIC_NUMBER = 999_999 as const;
export const QUESTION_SUMMARY_MAX_CHARS = 300 as const;
export const QUESTION_SOURCE_TOPICS_MAX = 6 as const;

/** 匹配独立 T 号（1..999999），避开 GPT4、T12_foo 与 ISO 时间戳 2026-12-20T16:00。 */
export const TOPIC_NUM_RE = /(?<![A-Za-z0-9_])T([1-9]\d{0,5})(?![A-Za-z0-9_])/gu;

/** 行内代码仅放行纯 T 号（如 `T42`），跳过带前后缀片段。 */
export const INLINE_CODE_TOPIC_RE = /^T([1-9]\d{0,5})$/u;

export type TopicTextSegment =
  | { kind: 'text'; value: string }
  | { kind: 'code'; value: string }
  | { kind: 'topic'; number: number; raw: string; codeLike: boolean };

function splitPlainText(input: string, out: TopicTextSegment[]): void {
  if (!input) return;
  TOPIC_NUM_RE.lastIndex = 0;
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = TOPIC_NUM_RE.exec(input)) !== null) {
    if (match.index > last) {
      out.push({ kind: 'text', value: input.slice(last, match.index) });
    }
    const num = Number(match[1]);
    if (Number.isSafeInteger(num) && num >= 1 && num <= MAX_TOPIC_NUMBER) {
      out.push({ kind: 'topic', number: num, raw: match[0], codeLike: false });
    } else {
      out.push({ kind: 'text', value: match[0] });
    }
    last = match.index + match[0].length;
  }
  if (last < input.length) {
    out.push({ kind: 'text', value: input.slice(last) });
  }
}

/**
 * 将包含普通文本、行内代码（`...`）与围栏代码块（```...```）的字符串拆分为渲染片段：
 * - 围栏代码块原样保留为 text，不解析其中的 T 号；
 * - 行内代码仅当内容精确等于 `T<正整数>` 时转为 codeLike 话题芯片；
 * - 普通文本按边界正则提取 T 号。
 */
export function splitTopicRefs(source: string): TopicTextSegment[] {
  if (!source) return [];
  const out: TopicTextSegment[] = [];
  const fenceRe = /```[\s\S]*?```/gu;
  let cursor = 0;
  let fenceMatch: RegExpExecArray | null;

  const parseOutsideFences = (chunk: string): void => {
    if (!chunk) return;
    const inlineRe = /`([^`\n]+)`/gu;
    let pos = 0;
    let codeMatch: RegExpExecArray | null;
    while ((codeMatch = inlineRe.exec(chunk)) !== null) {
      if (codeMatch.index > pos) {
        splitPlainText(chunk.slice(pos, codeMatch.index), out);
      }
      const inner = codeMatch[1];
      const exact = INLINE_CODE_TOPIC_RE.exec(inner.trim());
      if (exact) {
        const num = Number(exact[1]);
        if (Number.isSafeInteger(num) && num >= 1 && num <= MAX_TOPIC_NUMBER) {
          out.push({ kind: 'topic', number: num, raw: inner.trim(), codeLike: true });
        } else {
          out.push({ kind: 'code', value: inner });
        }
      } else {
        out.push({ kind: 'code', value: inner });
      }
      pos = codeMatch.index + codeMatch[0].length;
    }
    if (pos < chunk.length) {
      splitPlainText(chunk.slice(pos), out);
    }
  };

  while ((fenceMatch = fenceRe.exec(source)) !== null) {
    if (fenceMatch.index > cursor) {
      parseOutsideFences(source.slice(cursor, fenceMatch.index));
    }
    out.push({ kind: 'text', value: fenceMatch[0] });
    cursor = fenceMatch.index + fenceMatch[0].length;
  }
  if (cursor < source.length) {
    parseOutsideFences(source.slice(cursor));
  }
  return out;
}

/** 按首次出现顺序从文本中提取去重后的有效 T 号列表。 */
export function extractTopicNumbers(source: string, limit: number = QUESTION_SOURCE_TOPICS_MAX): number[] {
  if (!source || limit <= 0) return [];
  const seen = new Set<number>();
  const nums: number[] = [];
  for (const seg of splitTopicRefs(source)) {
    if (seg.kind !== 'topic') continue;
    if (seen.has(seg.number)) continue;
    seen.add(seg.number);
    nums.push(seg.number);
    if (nums.length >= limit) break;
  }
  return nums;
}

/** 判断点击事件是否落在可交互子元素（链接、按钮、输入框等）上，避免外层卡片误触发。 */
export function isInteractiveClickTarget(
  target: EventTarget | null,
  boundary?: Element | null,
): boolean {
  if (!target || typeof (target as Node).nodeType !== 'number') return false;
  let el: Element | null =
    (target as Node).nodeType === 1
      ? (target as Element)
      : (target as Node).parentElement;
  while (el && el !== boundary) {
    const tag = el.tagName.toUpperCase();
    if (
      tag === 'A' ||
      tag === 'BUTTON' ||
      tag === 'INPUT' ||
      tag === 'TEXTAREA' ||
      tag === 'SELECT' ||
      tag === 'LABEL' ||
      el.getAttribute('role') === 'button' ||
      el.getAttribute('role') === 'link'
    ) {
      return true;
    }
    el = el.parentElement;
  }
  return false;
}

export interface QuestionSourceTopic {
  number: number;
  topicId?: string;
  title?: string;
  custody?: 'owner' | 'lead' | '';
  inferred?: boolean;
  level: 1 | 2 | 3 | 4 | 5;
}

export interface FiveLevelSourceInput {
  explicitSources?: readonly Omit<QuestionSourceTopic, 'level'>[];
  approvalTopics?: readonly Omit<QuestionSourceTopic, 'level'>[];
  handoffSource?: Omit<QuestionSourceTopic, 'level'> | null;
  inboxReceiptTopics?: readonly Omit<QuestionSourceTopic, 'level'>[];
  fallbackTexts?: readonly (string | undefined | null)[];
  maxItems?: number;
}

export interface ResolvedQuestionSources {
  items: readonly QuestionSourceTopic[];
  omitted: number;
  label: '说明来自' | '依据来源';
}

/**
 * 5 级问题卡出处解析（由高到低去重，上限 6 条并统计省略数）：
 * 1) 显式来源；2) 高危审批话题；3) 转交/询问来源；4) 本轮唤醒收件箱涉及话题；5) 正文提取 T 号（标 inferred）。
 */
export function resolveFiveLevelQuestionSources(
  input: FiveLevelSourceInput,
): ResolvedQuestionSources {
  const maxItems = Math.max(1, input.maxItems ?? QUESTION_SOURCE_TOPICS_MAX);
  const all: QuestionSourceTopic[] = [];
  const seen = new Set<number>();

  const pushItem = (item: Omit<QuestionSourceTopic, 'level'>, level: 1 | 2 | 3 | 4 | 5): void => {
    if (!Number.isSafeInteger(item.number) || item.number < 1 || item.number > MAX_TOPIC_NUMBER) {
      return;
    }
    if (seen.has(item.number)) return;
    seen.add(item.number);
    all.push({
      ...item,
      inferred: level === 5 ? true : Boolean(item.inferred),
      level,
    });
  };

  for (const src of input.explicitSources ?? []) pushItem(src, 1);
  for (const src of input.approvalTopics ?? []) pushItem(src, 2);
  if (input.handoffSource) pushItem(input.handoffSource, 3);
  for (const src of input.inboxReceiptTopics ?? []) pushItem(src, 4);

  if (input.fallbackTexts && input.fallbackTexts.length > 0) {
    for (const txt of input.fallbackTexts) {
      if (!txt) continue;
      for (const num of extractTopicNumbers(txt, 64)) {
        pushItem({ number: num, inferred: true }, 5);
      }
    }
  }

  const items = all.slice(0, maxItems);
  const omitted = Math.max(0, all.length - items.length);
  return {
    items,
    omitted,
    label: items.length <= 1 && omitted === 0 ? '说明来自' : '依据来源',
  };
}
