/**
 * 话题 T 号识别、切分与按号路由纯函数（零 React / DOM 依赖，供 TopicChip / TopicText / Md / 单测共用）。
 * - 正文与纯文本中的 T1..T999999 均用统一边界正则识别，避免误伤标识符（如 GPT4、T12_foo）与 ISO 时间戳（2026-12-20T16:00）。
 * - Markdown 行内代码仅在整段内容精确匹配 T1..T999999 时转链，不误伤带后缀或代码片段。
 */

/** 合法话题号上界（6 位正整数，与服务端 /api/topics/by-number/:number 口径一致） */
export const MAX_TOPIC_NUMBER = 999_999;

/** 正文纯文本中独立 T 号匹配（全局，使用时注意不要复用带状态的 exec） */
export const TOPIC_NUM_RE = /(?<![A-Za-z0-9_])T([1-9]\d{0,5})(?![A-Za-z0-9_])/gu;

/** 快速判断一段文本里是否包含独立 T 号（无 g 标志，test 不留状态） */
export const HAS_TOPIC_NUM_RE = /(?<![A-Za-z0-9_])T[1-9]\d{0,5}(?![A-Za-z0-9_])/u;

/** Markdown 行内代码纯 T 号精确匹配：仅 `T12`、`T2594` 放行，`T2594_foo`、`T0`、`T12 bar` 均不误伤 */
export const INLINE_CODE_TOPIC_RE = /^T([1-9]\d{0,5})$/u;

/** 按号路由路径段校验（1 到 6 位正整数） */
export const TOPIC_NUM_PARAM_RE = /^[1-9]\d{0,5}$/u;

/** Md.tsx 站内话题链接协议前缀 */
export const COVEY_TOPIC_SCHEME = 'covey-topic:';
export const COVEY_TOPIC_NUM_SCHEME = 'covey-topic-num:';
export const COVEY_TOPIC_CODE_SCHEME = 'covey-topic-code:';

export type TopicTextPart =
  | { kind: 'text'; text: string }
  | { kind: 'topic'; text: string; number: number };

/** 将纯文本按独立 T 号切分为普通文本与话题编号交替序列 */
export function splitTopicText(text: string): TopicTextPart[] {
  if (!text || !HAS_TOPIC_NUM_RE.test(text)) {
    return text ? [{ kind: 'text', text }] : [];
  }
  const parts: TopicTextPart[] = [];
  let last = 0;
  for (const m of text.matchAll(TOPIC_NUM_RE)) {
    if (m.index === undefined) continue;
    const number: number = Number(m[1]);
    if (!Number.isInteger(number) || number < 1 || number > MAX_TOPIC_NUMBER) continue;
    if (m.index > last) {
      parts.push({ kind: 'text', text: text.slice(last, m.index) });
    }
    parts.push({ kind: 'topic', text: m[0], number });
    last = m.index + m[0].length;
  }
  if (last === 0) return [{ kind: 'text', text }];
  if (last < text.length) parts.push({ kind: 'text', text: text.slice(last) });
  return parts;
}

/** 判断行内代码节点值是否为纯 T 号（如 `T2594`）；命中返回正整数编号，否则 null */
export function matchInlineCodeTopic(value: string | undefined | null): number | null {
  if (!value) return null;
  const m: RegExpExecArray | null = INLINE_CODE_TOPIC_RE.exec(value);
  if (!m) return null;
  const n: number = Number(m[1]);
  return Number.isInteger(n) && n >= 1 && n <= MAX_TOPIC_NUMBER ? n : null;
}

/** 构造已解析话题或按号兜底的真实站内路由地址 */
export function topicChipHref(number: number, topicKey?: string | null): string {
  const key: string = (topicKey || '').trim();
  if (key) return `/topics/${encodeURIComponent(key)}`;
  return `/topics/num/${Math.trunc(number)}`;
}

/** 从路由参数解析合法正整数话题号；非法返回 null */
export function parseTopicNumberParam(raw: string | undefined | null): number | null {
  if (!raw || !TOPIC_NUM_PARAM_RE.test(raw)) return null;
  const n: number = Number(raw);
  return Number.isInteger(n) && n >= 1 && n <= MAX_TOPIC_NUMBER ? n : null;
}

/** 根据按号查询响应推导最终落地路径（管家、负责人、普通话题） */
export function resolvedTopicPath(res: { key: string; kind?: string; project_key?: string | null }): string {
  if (res.kind === 'butler') return '/butler';
  if (res.kind === 'lead' && res.project_key) return `/projects/${encodeURIComponent(res.project_key)}/chat`;
  return `/topics/${encodeURIComponent(res.key)}`;
}

/** 识别 Md 内部三种话题链接协议，供 urlTransform 放行 */
export function isCoveyTopicScheme(url: string): boolean {
  return (
    url.startsWith(COVEY_TOPIC_SCHEME)
    || url.startsWith(COVEY_TOPIC_NUM_SCHEME)
    || url.startsWith(COVEY_TOPIC_CODE_SCHEME)
  );
}

/** 从 `covey-topic-num:<n>` 或 `covey-topic-code:<n>` 解码正整数话题号 */
export function decodeCoveyTopicNumHref(href: string | undefined, scheme: string): number | null {
  if (!href || !href.startsWith(scheme)) return null;
  return parseTopicNumberParam(href.slice(scheme.length));
}

/** 从纯文本标签（如 `T2594`）提取话题号，供 Md 链接子节点复用 */
export function parseTopicLabelNumber(text: string): number | null {
  return matchInlineCodeTopic(text.trim());
}
