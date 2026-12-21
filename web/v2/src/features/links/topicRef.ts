/**
 * 话题编号（T 号）文本解析、点击目标识别与 5 级问题出处解析纯函数。
 */

export const MAX_TOPIC_NUMBER = 999_999 as const;
export const QUESTION_SUMMARY_MAX_CHARS = 300 as const;
export const QUESTION_SOURCE_TOPICS_MAX = 6 as const;

/** 匹配独立 T 号（1..999999），避开 URL、路径、版本号、小数、时间片段、下划线与 ISO 时间戳。 */
export const TOPIC_NUM_RE =
  /(?<![A-Za-z0-9_/\\.:-])T([1-9]\d{0,5})(?![A-Za-z0-9_/\\-]|(?:\.[A-Za-z0-9])|(?::\d))/gu;

const URL_SEGMENT_RE = /https?:\/\/[^\s<>'"`（）【】「」『』《》〈〉，。、；：！？]+/gu;

/** 行内代码仅放行纯 T 号（如 `T42`），跳过带前后缀片段。 */
export const INLINE_CODE_TOPIC_RE = /^T([1-9]\d{0,5})$/u;

export type TopicTextSegment =
  | { kind: 'text'; value: string }
  | { kind: 'code'; value: string }
  | { kind: 'topic'; number: number; raw: string; codeLike: boolean };

function splitNonUrlText(input: string, out: TopicTextSegment[]): void {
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

function splitPlainText(input: string, out: TopicTextSegment[]): void {
  if (!input) return;
  URL_SEGMENT_RE.lastIndex = 0;
  let last = 0;
  let urlMatch: RegExpExecArray | null;
  while ((urlMatch = URL_SEGMENT_RE.exec(input)) !== null) {
    if (urlMatch.index > last) {
      splitNonUrlText(input.slice(last, urlMatch.index), out);
    }
    out.push({ kind: 'text', value: urlMatch[0] });
    last = urlMatch.index + urlMatch[0].length;
  }
  if (last < input.length) {
    splitNonUrlText(input.slice(last), out);
  }
}

/**
 * 将包含普通文本、URL、行内代码（`...`）与围栏代码块（含 4+ 反引号嵌套与流式未闭合围栏）的字符串拆分为渲染片段：
 * - 单反引号行内代码内含三反引号（如 ` ``` `）按行内代码处理，绝不误开围栏；
 * - 闭合与未闭合围栏代码块（按起始反引号数 >=3 匹配闭合长度）、URL（遇中文标点自动截断）均保留为 text；
 * - 行内代码仅当内容精确等于 `T<正整数>` 时转为 codeLike 话题芯片；
 * - 全程单遍 O(n) 线性扫描，彻底防 ReDoS。
 */
export function splitTopicRefs(source: string): TopicTextSegment[] {
  if (!source) return [];
  const out: TopicTextSegment[] = [];
  const len = source.length;
  let plainStart = 0;
  let i = 0;

  const flushPlain = (end: number): void => {
    if (end > plainStart) {
      splitPlainText(source.slice(plainStart, end), out);
    }
  };

  while (i < len) {
    if (source.charCodeAt(i) !== 96 /* ` */) {
      i += 1;
      continue;
    }

    let runEnd = i + 1;
    while (runEnd < len && source.charCodeAt(runEnd) === 96) {
      runEnd += 1;
    }
    const runLen = runEnd - i;

    if (runLen >= 3) {
      // 围栏代码块：寻找下一段位于行首（至多 3 空格缩进且行尾仅余空白）且长度 >= runLen 的反引号串闭合
      flushPlain(i);
      let j = runEnd;
      let closedEnd = -1;
      const nlPos = source.indexOf('\n', runEnd);
      if (nlPos !== -1) {
        j = nlPos + 1;
        while (j < len) {
          let lineEnd = source.indexOf('\n', j);
          if (lineEnd === -1) lineEnd = len;
          let p = j;
          let spaces = 0;
          while (p < lineEnd && spaces < 3 && source.charCodeAt(p) === 32 /* space */) {
            p += 1;
            spaces += 1;
          }
          if (p < lineEnd && source.charCodeAt(p) === 96 /* ` */) {
            let closeEnd = p + 1;
            while (closeEnd < lineEnd && source.charCodeAt(closeEnd) === 96) {
              closeEnd += 1;
            }
            if (closeEnd - p >= runLen) {
              let trail = closeEnd;
              while (
                trail < lineEnd &&
                (source.charCodeAt(trail) === 32 ||
                  source.charCodeAt(trail) === 9 ||
                  source.charCodeAt(trail) === 13)
              ) {
                trail += 1;
              }
              if (trail === lineEnd) {
                closedEnd = lineEnd < len ? lineEnd + 1 : lineEnd;
                break;
              }
            }
          }
          j = lineEnd < len ? lineEnd + 1 : len;
        }
      }
      if (closedEnd === -1) {
        out.push({ kind: 'text', value: source.slice(i) });
        plainStart = len;
        break;
      }
      out.push({ kind: 'text', value: source.slice(i, closedEnd) });
      i = closedEnd;
      plainStart = closedEnd;
      continue;
    }

    // 行内代码（1 或 2 个反引号）：同行内寻找精确相同长度的闭合反引号串
    let j = runEnd;
    let inlineClose = -1;
    while (j < len && source.charCodeAt(j) !== 10 /* \n */) {
      if (source.charCodeAt(j) !== 96) {
        j += 1;
        continue;
      }
      let closeEnd = j + 1;
      while (closeEnd < len && source.charCodeAt(closeEnd) === 96) {
        closeEnd += 1;
      }
      if (closeEnd - j === runLen) {
        inlineClose = j;
        break;
      }
      j = closeEnd;
    }

    if (inlineClose === -1) {
      i = runEnd;
      continue;
    }

    flushPlain(i);
    const inner = source.slice(runEnd, inlineClose);
    const trimmed = inner.trim();
    const exact = INLINE_CODE_TOPIC_RE.exec(trimmed);
    if (exact) {
      const num = Number(exact[1]);
      if (Number.isSafeInteger(num) && num >= 1 && num <= MAX_TOPIC_NUMBER) {
        out.push({ kind: 'topic', number: num, raw: trimmed, codeLike: true });
      } else {
        out.push({ kind: 'code', value: inner });
      }
    } else {
      out.push({ kind: 'code', value: inner });
    }
    i = inlineClose + runLen;
    plainStart = i;
  }

  flushPlain(len);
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
  const rawMax = input.maxItems;
  const maxItems =
    typeof rawMax === 'number' && Number.isFinite(rawMax)
      ? Math.max(1, Math.trunc(rawMax))
      : QUESTION_SOURCE_TOPICS_MAX;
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
