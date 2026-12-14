/**
 * 用量战报 v2 共享母题注册入口（静态引入全部 44 套共享 SVG 模板，含 42 套在役与 2 套退场兼容）：
 * - 复用 covey/assets/usage_report/v2/ 同步过来的 registry.js 与 motifs/m01.js–m44.js；
 * - 供网页工坊实时渲染 SVG 与 2 倍高清 PNG 导出，保证和飞书 /report 100% 同源一致。
 */
import './usage-report/v2/registry.js';
import './usage-report/v2/motifs/m01.js';
import './usage-report/v2/motifs/m02.js';
import './usage-report/v2/motifs/m03.js';
import './usage-report/v2/motifs/m04.js';
import './usage-report/v2/motifs/m05.js';
import './usage-report/v2/motifs/m06.js';
import './usage-report/v2/motifs/m07.js';
import './usage-report/v2/motifs/m08.js';
import './usage-report/v2/motifs/m09.js';
import './usage-report/v2/motifs/m10.js';
import './usage-report/v2/motifs/m11.js';
import './usage-report/v2/motifs/m12.js';
import './usage-report/v2/motifs/m13.js';
import './usage-report/v2/motifs/m14.js';
import './usage-report/v2/motifs/m15.js';
import './usage-report/v2/motifs/m16.js';
import './usage-report/v2/motifs/m17.js';
import './usage-report/v2/motifs/m18.js';
import './usage-report/v2/motifs/m19.js';
import './usage-report/v2/motifs/m20.js';
import './usage-report/v2/motifs/m21.js';
import './usage-report/v2/motifs/m22.js';
import './usage-report/v2/motifs/m23.js';
import './usage-report/v2/motifs/m24.js';
import './usage-report/v2/motifs/m25.js';
import './usage-report/v2/motifs/m26.js';
import './usage-report/v2/motifs/m27.js';
import './usage-report/v2/motifs/m28.js';
import './usage-report/v2/motifs/m29.js';
import './usage-report/v2/motifs/m30.js';
import './usage-report/v2/motifs/m31.js';
import './usage-report/v2/motifs/m32.js';
import './usage-report/v2/motifs/m33.js';
import './usage-report/v2/motifs/m34.js';
import './usage-report/v2/motifs/m35.js';
import './usage-report/v2/motifs/m36.js';
import './usage-report/v2/motifs/m37.js';
import './usage-report/v2/motifs/m38.js';
import './usage-report/v2/motifs/m39.js';
import './usage-report/v2/motifs/m40.js';
import './usage-report/v2/motifs/m41.js';
import './usage-report/v2/motifs/m42.js';
import './usage-report/v2/motifs/m43.js';
import './usage-report/v2/motifs/m44.js';
import type { UsageReportV2View } from './usageReportV2';

interface CoveyReportPaletteMeta {
  name: string;
  [key: string]: string;
}

interface CoveyReportApi {
  W: number;
  H: number;
  FALLBACK: string;
  registerCopyBank?: (bank: unknown) => void;
  isEligible?: (id: string, view: UsageReportV2View) => boolean;
  resolve: (view: UsageReportV2View) => string;
  renderMotif: (view: UsageReportV2View, opts?: Record<string, unknown>) => string;
  info: (id: string) => { palettes: CoveyReportPaletteMeta[] } | null;
  registered: () => string[];
}

function getRegistry(): CoveyReportApi {
  const root = (typeof window !== 'undefined' ? window : globalThis) as unknown as { CoveyReport?: CoveyReportApi };
  if (!root.CoveyReport) {
    throw new Error('用量战报共享母题注册表尚未加载');
  }
  return root.CoveyReport;
}

/** 注册文案库元数据表，供共享 registry.js 按服务端短句 id 反查声明的 family/prints */
export function registerV2CopyBank(bank: unknown): void {
  getRegistry().registerCopyBank?.(bank);
}

export function registeredV2Motifs(): string[] {
  return getRegistry().registered();
}

export function resolveV2Motif(view: UsageReportV2View): string {
  return getRegistry().resolve(view);
}

export function renderV2Motif(view: UsageReportV2View): string {
  return getRegistry().renderMotif(view, {});
}

export function v2MotifPaletteName(motifId: string, variant: number): string {
  const info = getRegistry().info(motifId);
  if (!info || info.palettes.length === 0) return '';
  const idx = Math.max(0, Math.min(variant, info.palettes.length - 1));
  return info.palettes[idx]?.name ?? '';
}
