import type { QuestionDecisionPack, QuestionItem, QuestionKind, QuestionOption, QuestionOptionSample } from '@shared/api.interface';
import { isRecommended, withoutRecommended } from './recommended';

const DECISION_PACK_KINDS: ReadonlySet<QuestionKind> = new Set<QuestionKind>(['decision', 'owner_asked']);
// 与 covey/core/daily_briefing.py PLAN_URL / BAD_ESCAPE 与服务端 workbench.shapes.ts 三层同口径
const PLAN_HOST_LABEL = '[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?';
const PLAN_URL_RE = new RegExp(`^https://${PLAN_HOST_LABEL}(?:\\.${PLAN_HOST_LABEL})+(?:[/?#][A-Za-z0-9._~:/?#&=+%,-]*)?$`, 'u');
const BAD_ESCAPE_RE = /%(?![0-9A-Fa-f]{2})/u;
const IPV4_PART_RE = /^(?:0x[0-9a-f]*|[0-9]+)$/iu;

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

/** 高价值决策卡（decision / owner_asked）返回整份可见的紧凑决策包；其他题只显示写明的不选推荐代价，和飞书卡片一致，没写返回 null */
export function visibleDecisionPack(q: QuestionItem): QuestionDecisionPack | null {
  if (!q.decision_pack) return null;
  const raw: QuestionDecisionPack = isDecisionPackKind(q.kind) ? q.decision_pack : { cost: q.decision_pack.cost };
  const background: string = typeof raw.background === 'string' ? raw.background.trim() : '';
  const rawExpanded: string = background && typeof raw.expanded_background === 'string' ? raw.expanded_background.trim() : '';
  const expandedBackground: string = rawExpanded && rawExpanded !== background ? rawExpanded : '';
  const evidence: string = typeof raw.evidence === 'string' ? raw.evidence.trim() : '';
  const cost: string = typeof raw.cost === 'string' ? raw.cost.trim() : '';
  const planUrl: string = safePlanUrl(raw.plan_url);
  const planTitle: string = planUrl && typeof raw.plan_title === 'string' ? raw.plan_title.trim() : '';
  if (!background && !evidence && !cost && !planUrl) return null;
  return {
    ...(background ? { background } : {}),
    ...(expandedBackground ? { expanded_background: expandedBackground } : {}),
    ...(evidence ? { evidence } : {}),
    ...(cost ? { cost } : {}),
    ...(planUrl ? { plan_url: planUrl } : {}),
    ...(planTitle ? { plan_title: planTitle } : {}),
  };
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
