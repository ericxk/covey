/** 统一 4 级模型目录（Harness → 供应商 → 模型 → 思考预算）的纯函数：供设置页、插件模型绑定与备用优先级共用。 */
import type {
  ModelCatalogEffort,
  ModelCatalogHarness,
  ModelCatalogModel,
  ModelCatalogProvider,
} from '@shared/api.interface';
import { formatModelName } from './modelName';

export interface CatalogSelection {
  harness: string;
  provider: string;
  model: string;
  effort: string;
}

export interface CatalogResolveOptions {
  allowEmpty?: boolean;
  allowDefaultEffort?: boolean;
}

const OWN_PROVIDER_IDS = new Set(['', 'anthropic', 'openai', 'google']);

/** 归一思考预算：空串与占位值 "default" 均视作模型默认 */
export function normalizeCatalogEffort(effort: string | null | undefined): string {
  const clean: string = String(effort ?? '').trim();
  return clean.toLowerCase() === 'default' ? '' : clean;
}

/** 判断供应商是否为 Harness 自带登录通道（用于在按钮摘要里省略“自带”字样，对齐 ModelPicker） */
export function isOwnCatalogProvider(
  provider: ModelCatalogProvider | undefined,
  harness: ModelCatalogHarness | undefined,
): boolean {
  if (!provider) return true;
  if (typeof provider.own === 'boolean') return provider.own;
  const pid: string = provider.id.trim().toLowerCase();
  if (OWN_PROVIDER_IDS.has(pid) || (harness && pid === harness.harness.trim().toLowerCase())) return true;
  if (provider.label.trim().endsWith('自带')) return true;
  return provider.models.length > 0 && provider.models.every((m: ModelCatalogModel) => !m.id.includes('/'));
}

/** 列出模型的真实思考预算档位（可选滤除占位项 "default"） */
export function catalogEffortChoices(
  model: ModelCatalogModel | undefined,
  allowDefaultEffort = false,
): readonly ModelCatalogEffort[] {
  const raw = model?.efforts ?? [];
  if (!allowDefaultEffort) return raw;
  return raw.filter((e: ModelCatalogEffort) => normalizeCatalogEffort(e.value).length > 0);
}

/** 在目录中定位 (harness, provider, model) 三级对象；provider 省略时自动按 model.id 反查所属供应商 */
export function findCatalogEntries(
  catalog: readonly ModelCatalogHarness[],
  harness: string,
  modelId: string,
  providerId = '',
): {
  harness?: ModelCatalogHarness;
  provider?: ModelCatalogProvider;
  model?: ModelCatalogModel;
} {
  let h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === harness);
  if (!h && !harness && modelId) {
    for (const cand of catalog) {
      const matchedP = cand.providers.find((x: ModelCatalogProvider) =>
        x.models.some((m: ModelCatalogModel) => m.id === modelId),
      );
      if (matchedP) {
        const matchedM = matchedP.models.find((m: ModelCatalogModel) => m.id === modelId);
        return { harness: cand, provider: matchedP, model: matchedM };
      }
    }
  }
  if (!h) return {};
  let p: ModelCatalogProvider | undefined = providerId
    ? h.providers.find((x: ModelCatalogProvider) => x.id === providerId)
    : undefined;
  if (!p && modelId) {
    p = h.providers.find((x: ModelCatalogProvider) => x.models.some((m: ModelCatalogModel) => m.id === modelId));
  }
  p = p ?? h.providers[0];
  const m: ModelCatalogModel | undefined = p && modelId
    ? p.models.find((x: ModelCatalogModel) => x.id === modelId)
    : undefined;
  return { harness: h, provider: p, model: m };
}

/** 结合模型的思考预算档位与 runs 映射表，计算应选中的思考预算 */
export function fitCatalogEffort(
  model: ModelCatalogModel | undefined,
  wanted: string | undefined,
  allowDefaultEffort = false,
): string {
  const choices = catalogEffortChoices(model, allowDefaultEffort);
  const raw: string = String(wanted ?? '').trim();
  if (allowDefaultEffort) {
    const clean: string = normalizeCatalogEffort(raw);
    if (!clean) return '';
    if (choices.some((e: ModelCatalogEffort) => e.value === clean)) return clean;
    const mapped: string = model?.runs?.[clean] ?? '';
    if (mapped && choices.some((e: ModelCatalogEffort) => e.value === mapped)) return mapped;
    return '';
  }
  if (!choices.length) return '';
  if (raw && choices.some((e: ModelCatalogEffort) => e.value === raw)) return raw;
  const mapped: string = raw ? (model?.runs?.[raw] ?? '') : '';
  if (mapped && choices.some((e: ModelCatalogEffort) => e.value === mapped)) return mapped;
  const def: string = String(model?.default_effort ?? '').trim();
  if (def && choices.some((e: ModelCatalogEffort) => e.value === def)) return def;
  return choices[0]?.value ?? '';
}

/** 将外部输入规范化为四级选型值（保留已存但暂离目录的字段，方便用户看出并改选） */
export function resolveCatalogSelection(
  catalog: readonly ModelCatalogHarness[],
  input: Partial<CatalogSelection>,
  options: CatalogResolveOptions = {},
): CatalogSelection {
  const allowEmpty: boolean = Boolean(options.allowEmpty);
  const allowDefaultEffort: boolean = Boolean(options.allowDefaultEffort);
  const rawH: string = String(input.harness ?? '').trim();
  const rawP: string = String(input.provider ?? '').trim();
  const rawM: string = String(input.model ?? '').trim();
  const rawE: string = String(input.effort ?? '').trim();

  if (allowEmpty && !rawH && !rawM) {
    return { harness: '', provider: '', model: '', effort: '' };
  }

  let h: ModelCatalogHarness | undefined = rawH
    ? catalog.find((x: ModelCatalogHarness) => x.harness === rawH)
    : undefined;
  if (!h && !rawH && rawM) {
    h = catalog.find((x: ModelCatalogHarness) =>
      x.providers.some((p: ModelCatalogProvider) => p.models.some((m: ModelCatalogModel) => m.id === rawM)),
    );
  }
  if (!h && !rawH) {
    h = catalog[0];
  }
  if (!h) {
    return {
      harness: rawH,
      provider: rawP,
      model: rawM,
      effort: allowDefaultEffort ? normalizeCatalogEffort(rawE) : rawE,
    };
  }

  let p: ModelCatalogProvider | undefined = rawP
    ? h.providers.find((x: ModelCatalogProvider) => x.id === rawP)
    : undefined;
  if (!p && rawM) {
    p = h.providers.find((x: ModelCatalogProvider) => x.models.some((m: ModelCatalogModel) => m.id === rawM));
  }
  p = p ?? h.providers[0];

  const matchedModel: ModelCatalogModel | undefined = p
    ? (rawM ? p.models.find((m: ModelCatalogModel) => m.id === rawM) : p.models[0])
    : undefined;
  const modelId: string = matchedModel ? matchedModel.id : (rawM || p?.models[0]?.id || '');
  const effort: string = matchedModel
    ? fitCatalogEffort(matchedModel, rawE, allowDefaultEffort)
    : (allowDefaultEffort ? normalizeCatalogEffort(rawE) : rawE);

  return {
    harness: h.harness,
    provider: p?.id ?? rawP,
    model: modelId,
    effort,
  };
}

/** 切换 Harness 时联动定位其首个供应商、首个模型及匹配思考预算 */
export function pickCatalogHarness(
  catalog: readonly ModelCatalogHarness[],
  cur: CatalogSelection,
  nextHarness: string,
  options: CatalogResolveOptions = {},
): CatalogSelection {
  if (!nextHarness) {
    return { harness: '', provider: '', model: '', effort: '' };
  }
  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === nextHarness);
  const p: ModelCatalogProvider | undefined = h?.providers[0];
  const m: ModelCatalogModel | undefined = p?.models[0];
  return {
    harness: nextHarness,
    provider: p?.id ?? '',
    model: m?.id ?? '',
    effort: fitCatalogEffort(m, cur.effort, Boolean(options.allowDefaultEffort)),
  };
}

/** 切换供应商时联动定位其首个模型及匹配思考预算 */
export function pickCatalogProvider(
  catalog: readonly ModelCatalogHarness[],
  cur: CatalogSelection,
  nextProvider: string,
  options: CatalogResolveOptions = {},
): CatalogSelection {
  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === cur.harness);
  const p: ModelCatalogProvider | undefined = h?.providers.find((x: ModelCatalogProvider) => x.id === nextProvider);
  const m: ModelCatalogModel | undefined = p?.models[0];
  return {
    harness: cur.harness,
    provider: nextProvider,
    model: m?.id ?? '',
    effort: fitCatalogEffort(m, cur.effort, Boolean(options.allowDefaultEffort)),
  };
}

/** 切换模型时保留兼容思考预算或落回该模型推荐档 */
export function pickCatalogModel(
  catalog: readonly ModelCatalogHarness[],
  cur: CatalogSelection,
  nextModel: string,
  options: CatalogResolveOptions = {},
): CatalogSelection {
  const { provider, model } = findCatalogEntries(catalog, cur.harness, nextModel, cur.provider);
  return {
    harness: cur.harness,
    provider: provider?.id ?? cur.provider,
    model: nextModel,
    effort: fitCatalogEffort(model, cur.effort, Boolean(options.allowDefaultEffort)),
  };
}

/** 格式化模型展示名：保留未命中目录时的路由前缀，与 ModelPicker 保持一致 */
function formatDisplayModel(modelId: string, modelLabel?: string): string {
  const base: string = (modelLabel || modelId).trim();
  if (!base) return '';
  const slash: number = base.lastIndexOf('/');
  if (!modelLabel && slash > 0 && slash < base.length - 1) {
    const prefix: string = base.slice(0, slash + 1);
    const tail: string = base.slice(slash + 1);
    return `${prefix}${formatModelName(tail) || tail}`;
  }
  return formatModelName(base) || base;
}

/** 按与 ModelPicker 完全一致的口径输出触发按钮摘要段：{ head: Harness, rest: [非自带供应商?, 模型, 思考预算?] } */
export function formatCatalogSummaryParts(
  catalog: readonly ModelCatalogHarness[],
  input: Partial<CatalogSelection>,
  options: { emptyLabel?: string; includeEffort?: boolean } = {},
): { head: string; rest: string[] } {
  const emptyLabel: string = options.emptyLabel ?? '跟随默认模型';
  const includeEffort: boolean = options.includeEffort !== false;
  const rawH: string = String(input.harness ?? '').trim();
  const rawP: string = String(input.provider ?? '').trim();
  const rawM: string = String(input.model ?? '').trim();
  const rawE: string = normalizeCatalogEffort(input.effort);

  if (!rawH && !rawM) return { head: emptyLabel, rest: [] };

  const { harness: hEntry, provider: pEntry, model: mEntry } = findCatalogEntries(catalog, rawH, rawM, rawP);
  const head: string = hEntry?.label || rawH || formatDisplayModel(rawM);
  const rest: string[] = [];

  if (hEntry && pEntry && !isOwnCatalogProvider(pEntry, hEntry)) {
    const provText: string = pEntry.label.trim();
    if (provText) rest.push(provText);
  }
  if (rawM) {
    const mText: string = formatDisplayModel(rawM, mEntry?.label);
    if (mText && mText !== head) rest.push(mText);
  }
  if (includeEffort && rawE) {
    const matchedEffort = mEntry?.efforts.find((ef: ModelCatalogEffort) => ef.value === rawE);
    const eText: string = matchedEffort?.label || rawE;
    if (eText && eText.toLowerCase() !== 'default') rest.push(eText);
  }

  return { head, rest };
}

/** 单行模型路由摘要：Harness ·（非自带供应商）· 模型 · 思考预算 */
export function formatCatalogRouteLine(
  catalog: readonly ModelCatalogHarness[],
  input: Partial<CatalogSelection>,
  emptyLabel = '跟随默认模型',
): string {
  const { head, rest } = formatCatalogSummaryParts(catalog, input, { emptyLabel });
  return [head, ...rest].filter(Boolean).join(' · ') || emptyLabel;
}
