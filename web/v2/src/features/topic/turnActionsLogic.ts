/**
 * 消息底部动作条纯逻辑（零 React / DOM 依赖）：
 * - 生成「引用追问」Markdown 引文并按最大长度安全截断（补省略号，绝不静默丢尾）；
 * - 格式化 T 号与任务引用串，无 T 号或任务号时诚实降级不伪造编号。
 */

export const QUOTE_PREVIEW_MAX_CHARS = 160 as const;

export function buildQuoteFollowUpText(params: {
  replyText: string;
  jobId?: string | null;
  topicNumber?: number | null;
}): string {
  const normalized = params.replyText.replace(/\s+/gu, ' ').trim();
  const headerParts: string[] = [];
  if (typeof params.topicNumber === 'number' && Number.isFinite(params.topicNumber) && params.topicNumber >= 1) {
    headerParts.push(`T${Math.trunc(params.topicNumber)}`);
  }
  const cleanJob = (params.jobId ?? '').trim();
  if (cleanJob) {
    headerParts.push(`#${cleanJob}`);
  }
  const label = headerParts.length > 0 ? `引用 ${headerParts.join(' ')} 回复` : '引用上轮回复';
  if (!normalized) {
    return `> ${label}\n\n`;
  }
  const chars = Array.from(normalized);
  const clipped =
    chars.length > QUOTE_PREVIEW_MAX_CHARS
      ? `${chars.slice(0, QUOTE_PREVIEW_MAX_CHARS).join('')}…`
      : normalized;
  return `> ${label}：${clipped}\n\n`;
}

export function buildTopicNumberCopyText(
  topicNumber: number | null | undefined,
): string | null {
  if (typeof topicNumber !== 'number' || !Number.isFinite(topicNumber) || topicNumber < 1) {
    return null;
  }
  return `T${Math.trunc(topicNumber)}`;
}

export function buildTurnCitationText(params: {
  topicNumber?: number | null;
  topicTitle?: string | null;
  jobId?: string | null;
}): string | null {
  const parts: string[] = [];
  const tNum = buildTopicNumberCopyText(params.topicNumber);
  if (tNum) parts.push(tNum);
  const cleanJob = (params.jobId ?? '').trim();
  if (cleanJob) parts.push(`任务 #${cleanJob}`);
  const title = (params.topicTitle ?? '').trim();
  if (title) parts.push(title);
  return parts.length > 0 ? parts.join(' · ') : null;
}

export function mergeQuotedTextIntoDraft(currentDraft: string, quoteBlock: string): string {
  const trimmedDraft = currentDraft.trim();
  if (!trimmedDraft) return quoteBlock;
  if (currentDraft.includes(quoteBlock.trim())) return currentDraft;
  return `${quoteBlock}${currentDraft}`;
}
