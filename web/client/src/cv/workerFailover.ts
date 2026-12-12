/** 干活话题备用池前端纯逻辑：规则校验、模型目录展开、载荷构造、冷却线路与话题切备文案。单测在 scripts/worker-failover.test.mjs。 */
import type {
  ModelCatalogEffort,
  ModelCatalogHarness,
  ModelCatalogModel,
  ModelCatalogProvider,
  SettingsWorkerFailover,
  TopicWorkerFailover,
  WorkerFailoverKinds,
  WorkerFailoverResting,
  WorkerFailoverRule,
} from '@shared/api.interface';
import { formatModelName, formatModelSentence } from './modelName';
import { leftWords, whenWords } from './quota';

export const DEFAULT_WORKER_FAILOVER_KINDS: WorkerFailoverKinds = {
  enabled: 'bridge_worker_backup',
  on_refusal: 'bridge_worker_backup_refusal',
  rules: 'bridge_worker_backup_rules',
  restore: 'bridge_worker_backup_restore',
};

export const DEFAULT_MAX_RULES = 2;

export const WORKER_REASON_LABELS: Readonly<Record<string, string>> = {
  rate_limited: '限流',
  quota_exhausted: '额度用完',
  server_fault: '上游连续出错',
  policy: '安全拒答',
  policy_refusal: '安全拒答',
};

export interface CatalogModelChoice {
  id: string;
  label: string;
  providerId: string;
  providerLabel: string;
  efforts: readonly ModelCatalogEffort[];
  defaultEffort: string;
}

export interface RestingRouteView {
  key: string;
  label: string;
  reason: string;
  clock: string;
  left: string;
  until: number;
}

export interface TopicFailoverSummary {
  lead: string;
  fromLabel: string;
  toLabel: string;
  reasonLabel: string;
  summary: string;
  fullTitle: string;
}

/** 切备原因文案：优先用后端推来的 reason_words，缺省按错因码兜底 */
export function workerReasonWords(code: string, provided?: string): string {
  const clean: string = (provided ?? '').trim();
  if (clean) return clean;
  return WORKER_REASON_LABELS[code] ?? '线路受限';
}

/** 话题顶栏切备提示条文案：原模型、切备原因与当前备用模型 */
export function formatTopicFailoverBar(failover: TopicWorkerFailover): TopicFailoverSummary {
  const fromRaw: string = failover.from.label || (failover.from.model ? `${failover.from.harness} · ${failover.from.model}` : failover.from.harness);
  const toRaw: string = failover.to.label || (failover.to.model ? `${failover.to.harness} · ${failover.to.model}` : failover.to.harness);
  const fromLabel: string = formatModelSentence(fromRaw);
  const toLabel: string = formatModelSentence(toRaw);
  const reasonLabel: string = workerReasonWords(failover.reason, failover.reason_words);
  const lead: string = failover.auto ? '已自动切备' : '已切备用';
  const summary = `原 ${fromLabel} 因${reasonLabel} → 现用 ${toLabel}`;
  const fullTitle = `${lead} · ${summary}`;
  return { lead, fromLabel, toLabel, reasonLabel, summary, fullTitle };
}

/** 开关写操作载荷（启用总开关或遇到安全拒答自动交接） */
export function workerSwitchPayload(kind: string, on: boolean): { what: 'row'; kind: string; option: 'on' | 'off' } {
  return { what: 'row', kind, option: on ? 'on' : 'off' };
}

/** 整份规则列表替换载荷（去除前端展示用 label，仅传协议字段） */
export function workerRulesPayload(
  rules: readonly WorkerFailoverRule[],
  kind: string = DEFAULT_WORKER_FAILOVER_KINDS.rules,
): { what: 'row'; kind: string; option: string } {
  const wire = rules.map((r: WorkerFailoverRule) => ({
    from: { harness: r.from.harness.trim(), model: r.from.model.trim() },
    to: { harness: r.to.harness.trim(), model: r.to.model.trim(), effort: r.to.effort.trim() },
  }));
  return { what: 'row', kind, option: JSON.stringify(wire) };
}

/** 话题一键切回原模型载荷 */
export function workerRestorePayload(
  topicKey: string,
  kind: string = DEFAULT_WORKER_FAILOVER_KINDS.restore,
): { what: 'row'; kind: string; option: string } {
  return { what: 'row', kind, option: topicKey };
}

/** 将同一 Harness 下各供应商的模型展开成扁平可选列表，多供应商时附带供应商前缀区分同名模型 */
export function catalogModelsFor(catalog: readonly ModelCatalogHarness[], harness: string): CatalogModelChoice[] {
  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === harness);
  if (!h) return [];
  const multiProvider: boolean = h.providers.length > 1;
  const out: CatalogModelChoice[] = [];
  const seen = new Set<string>();
  for (const p of h.providers as readonly ModelCatalogProvider[]) {
    for (const m of p.models as readonly ModelCatalogModel[]) {
      if (!m.id || seen.has(m.id)) continue;
      seen.add(m.id);
      const nice: string = formatModelName(m.label || m.id);
      const needProv: boolean = multiProvider && Boolean(p.label) && !nice.toLowerCase().includes(p.label.toLowerCase());
      out.push({
        id: m.id,
        label: needProv ? `${p.label} · ${nice}` : nice,
        providerId: p.id,
        providerLabel: p.label,
        efforts: m.efforts ?? [],
        defaultEffort: m.default_effort ?? '',
      });
    }
  }
  return out;
}

/** 查找某个 Harness 下指定模型支持的思考预算列表 */
export function catalogEffortsFor(catalog: readonly ModelCatalogHarness[], harness: string, modelId: string): readonly ModelCatalogEffort[] {
  if (!harness || !modelId) return [];
  return catalogModelsFor(catalog, harness).find((m: CatalogModelChoice) => m.id === modelId)?.efforts ?? [];
}

/** 规则一侧的展示名：优先用后端 label，否则结合模型目录拼可读名称 */
export function formatRuleSide(
  side: { harness: string; model: string; effort?: string; label?: string },
  catalog: readonly ModelCatalogHarness[],
  isSource: boolean,
): string {
  if (side.label && side.label.trim()) {
    const formatted: string = formatModelSentence(side.label.trim());
    if (isSource && !side.model && !formatted.includes('全部模型')) return `${formatted} · 全部模型`;
    return formatted;
  }
  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === side.harness);
  const hLabel: string = h?.label || side.harness;
  if (!side.model) return isSource ? `${hLabel} · 全部模型` : hLabel;
  const m: CatalogModelChoice | undefined = catalogModelsFor(catalog, side.harness).find((x: CatalogModelChoice) => x.id === side.model);
  const mLabel: string = m?.label || formatModelName(side.model);
  const effortSuffix: string = !isSource && side.effort ? `（${side.effort}）` : '';
  return `${hLabel} · ${mLabel}${effortSuffix}`;
}

/** 新增规则时的智能默认草稿：优先挑一个与已有规则不重源、且原/备不同的组合 */
export function pickDefaultRuleDraft(
  catalog: readonly ModelCatalogHarness[],
  existing: readonly WorkerFailoverRule[],
): WorkerFailoverRule | null {
  const usable: Array<{ harness: ModelCatalogHarness; models: CatalogModelChoice[] }> = catalog
    .map((harness: ModelCatalogHarness) => ({ harness, models: catalogModelsFor(catalog, harness.harness) }))
    .filter((entry) => entry.models.length > 0);
  if (!usable.length) return null;

  const usedSources = new Set<string>(existing.map((r: WorkerFailoverRule) => `${r.from.harness}\0${r.from.model}`));
  if (usable.length >= 2) {
    const src = usable.find((u) => !usedSources.has(`${u.harness.harness}\0`)) ?? usable[0];
    const dst = usable.find((u) => u.harness.harness !== src.harness.harness) ?? usable[1];
    return {
      from: { harness: src.harness.harness, model: '' },
      to: { harness: dst.harness.harness, model: dst.models[0].id, effort: '' },
    };
  }
  const only = usable[0];
  const fromModel: string = only.models.length >= 2
    ? (only.models.find((m) => !usedSources.has(`${only.harness.harness}\0${m.id}`))?.id ?? only.models[0].id)
    : '';
  const targetModel = only.models.find((m) => m.id !== fromModel) ?? only.models[0];
  return {
    from: { harness: only.harness.harness, model: fromModel },
    to: { harness: only.harness.harness, model: targetModel.id, effort: '' },
  };
}

/** 校验单条草稿规则：同时对照已有规则与模型目录，返回中文原因或 null（通过） */
export function validateWorkerRuleDraft(
  draft: WorkerFailoverRule,
  existing: readonly WorkerFailoverRule[],
  catalog: readonly ModelCatalogHarness[],
  options: { editIndex?: number | null; maxRules?: number } = {},
): string | null {
  const editIndex: number | null = options.editIndex ?? null;
  const maxRules: number = options.maxRules ?? DEFAULT_MAX_RULES;
  if (editIndex === null && existing.length >= maxRules) {
    return `最多配置 ${maxRules} 条备用规则，请先编辑或删掉已有规则`;
  }
  const fh: string = draft.from.harness.trim();
  const fm: string = draft.from.model.trim();
  const th: string = draft.to.harness.trim();
  const tm: string = draft.to.model.trim();
  const te: string = draft.to.effort.trim();
  if (!fh) return '请选择原线路的 Harness';
  if (!th) return '请选择备用模型的 Harness';
  if (!tm) return '请选择备用模型';
  if (fh === th && fm === tm) return '原线路和备用模型不能是同一个';
  const duplicate: boolean = existing.some(
    (r: WorkerFailoverRule, idx: number) => idx !== editIndex && r.from.harness.trim() === fh && r.from.model.trim() === fm,
  );
  if (duplicate) return '已有相同原线路的规则，请直接编辑原规则';
  if (catalog.length > 0) {
    const srcModels = catalogModelsFor(catalog, fh);
    if (!catalog.some((h) => h.harness === fh)) return `原 Harness（${fh}）未启用`;
    if (fm && !srcModels.some((m) => m.id === fm)) return `原模型（${fm}）不在可用目录里`;
    const dstModels = catalogModelsFor(catalog, th);
    if (!catalog.some((h) => h.harness === th)) return `备用 Harness（${th}）未启用`;
    const dstModel = dstModels.find((m) => m.id === tm);
    if (!dstModel) return `备用模型（${tm}）不在可用目录里`;
    if (te && !dstModel.efforts.some((e) => e.value === te)) {
      return `备用模型不支持思考预算「${te}」`;
    }
  }
  return null;
}

/** 校验整份规则列表（用于提交前兜底核对上限与每条合法性） */
export function validateWorkerRules(
  rules: readonly WorkerFailoverRule[],
  catalog: readonly ModelCatalogHarness[],
  maxRules: number = DEFAULT_MAX_RULES,
): string | null {
  if (rules.length > maxRules) return `最多配置 ${maxRules} 条备用规则`;
  for (let i = 0; i < rules.length; i += 1) {
    const err: string | null = validateWorkerRuleDraft(rules[i], rules, catalog, { editIndex: i, maxRules });
    if (err) return `第 ${i + 1} 条规则：${err}`;
  }
  return null;
}

/** 过滤并格式化当前仍在冷却中的线路 */
export function activeRestingRoutes(
  resting: readonly WorkerFailoverResting[] | undefined,
  nowSec: number,
): RestingRouteView[] {
  if (!Array.isArray(resting) || !resting.length) return [];
  return resting
    .filter((r: WorkerFailoverResting) => Number.isFinite(r.until) && r.until > nowSec)
    .sort((a: WorkerFailoverResting, b: WorkerFailoverResting) => a.until - b.until)
    .map((r: WorkerFailoverResting) => ({
      key: `${r.harness}:${r.model}:${r.code}`,
      label: formatModelSentence(r.label || (r.model ? `${r.harness} · ${r.model}` : r.harness)),
      reason: workerReasonWords(r.code),
      clock: whenWords(r.until),
      left: leftWords(r.until, nowSec),
      until: r.until,
    }));
}

/** 安全取出设置页推送里的写操作 kind 映射（缺字段时回退默认值） */
export function workerKindsOf(wf: Pick<SettingsWorkerFailover, 'kinds'> | undefined): WorkerFailoverKinds {
  return {
    enabled: wf?.kinds?.enabled || DEFAULT_WORKER_FAILOVER_KINDS.enabled,
    on_refusal: wf?.kinds?.on_refusal || DEFAULT_WORKER_FAILOVER_KINDS.on_refusal,
    rules: wf?.kinds?.rules || DEFAULT_WORKER_FAILOVER_KINDS.rules,
    restore: wf?.kinds?.restore || DEFAULT_WORKER_FAILOVER_KINDS.restore,
  };
}
