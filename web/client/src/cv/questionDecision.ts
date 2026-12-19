import type { QuestionDecisionPack, QuestionItem, QuestionKind, QuestionOption, QuestionOptionSample } from '@shared/api.interface';
import { isRecommended, withoutRecommended } from './recommended';

const DECISION_PACK_KINDS: ReadonlySet<QuestionKind> = new Set<QuestionKind>(['decision', 'owner_asked']);
const PLAN_URL_RE = /^https:\/\/[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+(?:\/[^\s"'<>`()（）[\]]*)?$/u;
const IPV4_RE = /^\d{1,3}(?:\.\d{1,3}){3}$/u;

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

/** 仅允许合规 https:// 域名链接，拦截 javascript:/data:/http:/内网 IP/本地回环与畸形字符 */
export function safePlanUrl(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  const url: string = raw.trim();
  if (!url || url.length > 512 || !PLAN_URL_RE.test(url) || /[\u0000-\u001f\u007f\\]/u.test(url)) return '';
  try {
    const parsed = new URL(url);
    const host: string = parsed.hostname.toLowerCase();
    if (parsed.protocol !== 'https:' || !host || host === 'localhost' || host === 'localhost.localdomain') return '';
    if (parsed.username || parsed.password || parsed.port || IPV4_RE.test(host) || host.includes(':')) return '';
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

function foldSpaces(text: string): string {
  return text.replace(/\s+/gu, ' ').trim();
}

/** 决策包已展示背景时，避免下方旧 .q-ctx 重复再画一遍同一段背景；若 context 有额外长段落，返回该全文供决策包内联展开 */
export function extraContextForPack(q: QuestionItem, pack: QuestionDecisionPack | null): string {
  if (!pack?.background || !q.context) return '';
  let ctx: string = foldSpaces(q.context);
  if (pack.plan_url) {
    ctx = foldSpaces(ctx.replace(pack.plan_url, '').replace(/[（(]\s*[）)]/gu, '').replace(/[：:]\s*$/u, ''));
  }
  const bg: string = foldSpaces(pack.background).replace(/…$/u, '');
  if (!ctx || ctx === bg || bg.startsWith(ctx)) return '';
  return q.context.trim();
}

export function shouldHideLegacyContext(q: QuestionItem, pack: QuestionDecisionPack | null): boolean {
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
