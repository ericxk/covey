import type { QuestionDecisionPack, QuestionItem, QuestionKind, QuestionOption, QuestionOptionSample } from '@shared/api.interface';
import { isRecommended, withoutRecommended } from './recommended';

const DECISION_PACK_KINDS: ReadonlySet<QuestionKind> = new Set<QuestionKind>(['decision', 'owner_asked']);
// 与 covey/core/daily_briefing.py PLAN_URL / BAD_ESCAPE 与服务端 workbench.shapes.ts 三层同口径
const PLAN_HOST_LABEL = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?';
const PLAN_URL_RE = new RegExp(`^https://${PLAN_HOST_LABEL}(?:\\.${PLAN_HOST_LABEL})+(?:[/?#][A-Za-z0-9._~:/?#&=+%,-]*)?$`, 'u');
const BAD_ESCAPE_RE = /%(?![0-9A-Fa-f]{2})/u;
const IPV4_PART_RE = /^(?:0x[0-9a-f]+|[0-9]+)$/iu;

export interface QuestionSampleEntry {
  optionIndex: number;
  option: QuestionOption;
  cleanLabel: string;
  description: string;
  recommended: boolean;
  sample: QuestionOptionSample;
  /** 在可放大图片灯箱中的下标（仅就绪的 image 样张 >= 0，其余为 -1） */
  galleryIndex: number;
}

export interface SampleLightboxImage {
  id: string;
  w?: number;
  h?: number;
  note: string;
  kind: 'shown';
}

export interface QuestionSampleGallery {
  entries: QuestionSampleEntry[];
  lightboxImages: SampleLightboxImage[];
}

function isNonCanonicalIpOrLocalHost(host: string): boolean {
  if (!host || host === 'localhost' || host === 'localhost.localdomain' || host.endsWith('.localhost') || host.includes(':')) {
    return true;
  }
  const labels: string[] = host.replace(/\.+$/u, '').split('.');
  if (!labels.length || !labels[labels.length - 1]) return true;
  if (IPV4_PART_RE.test(labels[labels.length - 1])) return true;
  return labels.length <= 4 && labels.every((part: string) => IPV4_PART_RE.test(part));
}

/** 仅允许合规 https:// 域名链接，与后端 daily_briefing.PLAN_URL / 服务端 safeHttpsPlanUrl 严格同口径 */
export function safePlanUrl(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  const url: string = raw.trim();
  if (!url || url.length > 512 || !PLAN_URL_RE.test(url) || BAD_ESCAPE_RE.test(url)) return '';
  const rawHost: string = url.slice('https://'.length).split(/[/?#]/u, 1)[0].toLowerCase();
  if (isNonCanonicalIpOrLocalHost(rawHost)) return '';
  try {
    const parsed = new URL(url);
    const host: string = parsed.hostname.toLowerCase();
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password || parsed.port) return '';
    if (isNonCanonicalIpOrLocalHost(host)) return '';
    return url;
  } catch {
    return '';
  }
}

export function isDecisionPackKind(kind: QuestionKind | undefined): boolean {
  return Boolean(kind && DECISION_PACK_KINDS.has(kind));
}

/** 仅高价值决策卡（decision / owner_asked）返回可见的紧凑决策包；普通一档确认与简单追问返回 null */
export function visibleDecisionPack(q: QuestionItem): QuestionDecisionPack | null {
  if (!isDecisionPackKind(q.kind) || !q.decision_pack) return null;
  const raw: QuestionDecisionPack = q.decision_pack;
  const background: string = typeof raw.background === 'string' ? raw.background.trim() : '';
  const evidence: string = typeof raw.evidence === 'string' ? raw.evidence.trim() : '';
  const cost: string = typeof raw.cost === 'string' ? raw.cost.trim() : '';
  const planUrl: string = safePlanUrl(raw.plan_url);
  const planTitle: string = planUrl && typeof raw.plan_title === 'string' ? raw.plan_title.trim() : '';
  if (!background && !evidence && !cost && !planUrl) return null;
  return {
    ...(background ? { background } : {}),
    ...(evidence ? { evidence } : {}),
    ...(cost ? { cost } : {}),
    ...(planUrl ? { plan_url: planUrl } : {}),
    ...(planTitle ? { plan_title: planTitle } : {}),
  };
}

function normalizeLines(text: string): string {
  const lines: string[] = [];
  let blank = false;
  for (const rawLine of text.replace(/\r\n?/gu, '\n').split('\n')) {
    const cleaned: string = rawLine.replace(/[ \t]+/gu, ' ').trim();
    if (!cleaned) {
      if (lines.length && !blank) {
        lines.push('');
        blank = true;
      }
      continue;
    }
    lines.push(cleaned);
    blank = false;
  }
  while (lines.length && !lines[lines.length - 1]) lines.pop();
  return lines.join('\n');
}

function stripPlanUrlFromContext(context: string, planUrl: string): string {
  if (!planUrl) return context;
  const idx: number = context.indexOf(planUrl);
  if (idx < 0) return context;
  const before: string = context.slice(0, idx).replace(/[：:（( \t]+$/u, '');
  const after: string = context.slice(idx + planUrl.length).replace(/^[）) \t]+/u, '');
  if (before && after && !before.endsWith('\n') && !after.startsWith('\n')) {
    return `${before} ${after}`;
  }
  return `${before}${after}`;
}

/** 决策包已展示背景时，保留多行段落比对：只有当 context 在保留换行后仍有额外内容（如被截断、显式背景外另有长说明或旧数据压扁了换行）时才返回全文供展开 */
export function extraContextForPack(q: QuestionItem, pack: QuestionDecisionPack | null): string {
  if (!pack?.background || !q.context) return '';
  const stripped: string = pack.plan_url ? stripPlanUrlFromContext(q.context, pack.plan_url) : q.context;
  const ctx: string = normalizeLines(stripped);
  const bg: string = normalizeLines(pack.background);
  if (!ctx || ctx === bg) return '';
  return q.context.trim();
}

/** 展开全文时若显式背景与 context 并非同一段文本，合并保留两段以免丢信息 */
export function expandedBackgroundForPack(pack: QuestionDecisionPack, fullContext: string): string {
  if (!fullContext) return pack.background ?? '';
  const bg: string = pack.background?.trim() ?? '';
  if (!bg) return fullContext;
  const bgHead: string = normalizeLines(bg).replace(/…$/u, '');
  const ctxNorm: string = normalizeLines(fullContext);
  if (!bgHead || ctxNorm.startsWith(bgHead) || ctxNorm.includes(bgHead)) return fullContext;
  return `${bg}\n\n${fullContext}`;
}

/** 手机端默认两行收紧后，判断是否有较长或多行摘要需要展示「展开全文」 */
export function packHasMobileOverflow(pack: QuestionDecisionPack): boolean {
  for (const field of [pack.background, pack.evidence, pack.cost]) {
    if (!field) continue;
    if (field.includes('\n') || Array.from(field).length > 44) return true;
  }
  return false;
}

export function shouldHideLegacyContext(pack: QuestionDecisionPack | null): boolean {
  return Boolean(pack?.background);
}

export function hasQuestionSamples(q: QuestionItem): boolean {
  return Array.isArray(q.options) && q.options.some((o: QuestionOption) => Boolean(o.sample));
}

/** 提取一道题里所有附带样张的选项，以及供灯箱左右切换与放大对比的图片列表 */
export function collectSampleGallery(q: QuestionItem): QuestionSampleGallery {
  const entries: QuestionSampleEntry[] = [];
  const lightboxImages: SampleLightboxImage[] = [];
  if (!Array.isArray(q.options)) return { entries, lightboxImages };
  for (let i = 0; i < q.options.length; i += 1) {
    const option: QuestionOption = q.options[i];
    const sample: QuestionOptionSample | undefined = option.sample;
    if (!sample) continue;
    const cleanLabel: string = withoutRecommended(option.label);
    const recommended: boolean = isRecommended(option.label);
    let galleryIndex = -1;
    if (sample.kind === 'image' && sample.image_id && !sample.gone) {
      galleryIndex = lightboxImages.length;
      const parts: string[] = [`${i + 1}. ${cleanLabel}`];
      if (sample.caption) parts.push(sample.caption);
      lightboxImages.push({
        id: sample.image_id,
        ...(sample.w ? { w: sample.w } : {}),
        ...(sample.h ? { h: sample.h } : {}),
        note: parts.join(' · '),
        kind: 'shown',
      });
    }
    entries.push({
      optionIndex: i,
      option,
      cleanLabel,
      description: option.description ?? '',
      recommended,
      sample,
      galleryIndex,
    });
  }
  return { entries, lightboxImages };
}
