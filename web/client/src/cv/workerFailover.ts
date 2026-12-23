/** 干活话题备用池前端纯逻辑：规则校验、模型目录展开、保留供应商前缀的路由展示、载荷构造、冷却列表与话题提示条文案。单测在 scripts/worker-failover.test.mjs。 */
import type {
  ModelCatalogEffort,
  ModelCatalogHarness,
  ModelCatalogModel,
  ModelCatalogProvider,
  SettingsWorkerFailover,
  TopicWorkerFailover,
  TurnFailureBackup,
  WorkerFailoverChainItem,
  WorkerFailoverKinds,
  WorkerFailoverResting,
  WorkerFailoverRule,
} from '@shared/api.interface';
import { formatCatalogRouteLine } from './modelCatalog';
import { formatModelName } from './modelName';
import { leftWords, whenWords } from './quota';

export const DEFAULT_WORKER_FAILOVER_KINDS: WorkerFailoverKinds = {
  enabled: 'bridge_worker_backup',
  on_refusal: 'bridge_worker_backup_refusal',
  rules: 'bridge_worker_backup_rules',
  restore: 'bridge_worker_backup_restore',
};

export const DEFAULT_MAX_RULES = 2;
export const DEFAULT_MAX_CHAIN = 8;

export const WORKER_REASON_LABELS: Readonly<Record<string, string>> = {
  rate_limited: '限流',
  quota_exhausted: '额度用完',
  server_fault: '上游连续出错',
  request_hung: '一直没有回应',
  policy: '安全拒答',
  policy_refusal: '安全拒答',
};

const TRAILING_EFFORT_RE = /^(.+?)(（[^）]+）)$/u;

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
  currentText: string;
  originText: string;
  summary: string;
  fullTitle: string;
}

/** 归一思考预算：后端对无档位模型只认空串表示“模型默认”，不认 "default" */
export function normalizeWorkerEffort(effort: string | null | undefined): string {
  const clean: string = String(effort ?? '').trim();
  return clean.toLowerCase() === 'default' ? '' : clean;
}

/** 过滤模型目录中的占位预算 "default"（下拉已有“模型默认”空项） */
function filterRealEfforts(efforts: readonly ModelCatalogEffort[] | undefined): ModelCatalogEffort[] {
  if (!Array.isArray(efforts) || !efforts.length) return [];
  return efforts.filter((e: ModelCatalogEffort) => normalizeWorkerEffort(e.value).length > 0);
}

/** 格式化单段模型名但保留供应商路由前缀（如 flux/claude-opus-5-5 → flux/Opus 5.5） */
function formatRouteSegment(segment: string): string {
  const trimmed: string = segment.trim();
  if (!trimmed) return '';
  const effortMatch = TRAILING_EFFORT_RE.exec(trimmed);
  const body: string = effortMatch ? effortMatch[1].trim() : trimmed;
  const suffix: string = effortMatch ? effortMatch[2] : '';
  const slash: number = body.lastIndexOf('/');
  if (slash > 0 && slash < body.length - 1) {
    const prefix: string = body.slice(0, slash + 1);
    const tail: string = body.slice(slash + 1);
    const niceTail: string = formatModelName(tail) || tail;
    return `${prefix}${niceTail}${suffix}`;
  }
  const niceBody: string = formatModelName(body) || body;
  return `${niceBody}${suffix}`;
}

/** 去掉与当前 Harness 重复的「自带」供应商前缀（如 Claude Code 下的「Claude 自带」→「自带」） */
export function shortProviderLabel(providerLabel: string, harnessLabel: string, harnessId = ''): string {
  const prov: string = providerLabel.trim();
  if (!prov) return '';
  const hLabel: string = harnessLabel.trim();
  const hFirst: string = hLabel.split(/\s+/u)[0] ?? '';
  const candidates: string[] = [hLabel, hFirst, harnessId.trim()]
    .filter((s: string) => s.length > 0)
    .sort((a: string, b: string) => b.length - a.length);
  const provLow: string = prov.toLowerCase();
  for (const prefix of candidates) {
    const prefLow: string = prefix.toLowerCase();
    if (!provLow.startsWith(prefLow)) continue;
    const rest: string = prov.slice(prefix.length).replace(/^[\s·/-]+/u, '').trim();
    if (rest === '自带') return '自带';
  }
  return prov;
}

/** 格式化含 " · " 的整句模型名，保留每段里的供应商路由前缀并去掉与 Harness 重复的「自带」前缀 */
export function formatRouteText(raw: string | null | undefined): string {
  const s: string = String(raw ?? '').trim();
  if (!s) return '';
  if (!s.includes('·')) return formatRouteSegment(s);
  const parts: string[] = s.split(/\s*·\s*/u).map((part: string) => part.trim()).filter(Boolean);
  const head: string = parts[0] ?? '';
  return parts
    .map((part: string, idx: number) => {
      if (idx === 0) return part;
      const clean: string = idx === 1 ? shortProviderLabel(part, head) : part;
      return formatRouteSegment(clean);
    })
    .filter(Boolean)
    .join(' · ');
}

/** 切到备用模型的原因文案：优先用后端推来的 reason_words，缺省按错因码兜底 */
export function workerReasonWords(code: string, provided?: string): string {
  const clean: string = (provided ?? '').trim();
  if (clean) return clean;
  return WORKER_REASON_LABELS[code] ?? '线路受限';
}

/** 将同一 Harness 下各供应商的模型展开成扁平可选列表，多供应商时附带供应商前缀区分同名模型 */
export function catalogModelsFor(catalog: readonly ModelCatalogHarness[], harness: string): CatalogModelChoice[] {
  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === harness);
  if (!h) return [];
  const multiProvider: boolean = h.providers.length > 1;
  const out: CatalogModelChoice[] = [];
  const seen = new Set<string>();
  for (const p of h.providers as readonly ModelCatalogProvider[]) {
    const provLabel: string = shortProviderLabel(p.label, h.label || h.harness, h.harness);
    for (const m of p.models as readonly ModelCatalogModel[]) {
      if (!m.id || seen.has(m.id)) continue;
      seen.add(m.id);
      const nice: string = formatModelName(m.label || m.id);
      const needProv: boolean = multiProvider && Boolean(provLabel) && !nice.toLowerCase().includes(provLabel.toLowerCase());
      out.push({
        id: m.id,
        label: needProv ? `${provLabel} · ${nice}` : nice,
        providerId: p.id,
        providerLabel: provLabel,
        efforts: filterRealEfforts(m.efforts),
        defaultEffort: normalizeWorkerEffort(m.default_effort),
      });
    }
  }
  return out;
}

/** 查找某个 Harness 下指定模型支持的思考预算列表（已滤除 default 占位项） */
export function catalogEffortsFor(catalog: readonly ModelCatalogHarness[], harness: string, modelId: string): readonly ModelCatalogEffort[] {
  if (!harness || !modelId) return [];
  return catalogModelsFor(catalog, harness).find((m: CatalogModelChoice) => m.id === modelId)?.efforts ?? [];
}

/** 统一格式化路由展示名：有目录且命中时沿用编辑器多供应商命名（如“自带 · Opus 5.5 / Flux · Opus 5.5”），未命中时保留 flux/ 等供应商前缀 */
export function formatWorkerRoute(
  route: { harness: string; model?: string; effort?: string; label?: string },
  catalog: readonly ModelCatalogHarness[] = [],
  options: { isSource?: boolean } = {},
): string {
  const isSource: boolean = Boolean(options.isSource);
  const harness: string = (route.harness ?? '').trim();
  const model: string = (route.model ?? '').trim();
  const effort: string = isSource ? '' : normalizeWorkerEffort(route.effort);
  const effortSuffix: string = effort ? `（${effort}）` : '';

  const h: ModelCatalogHarness | undefined = catalog.find((x: ModelCatalogHarness) => x.harness === harness);
  const hLabel: string = h?.label || harness;

  if (!model) {
    if (isSource) {
      if (h?.label) return `${h.label} · 全部模型`;
      const raw: string = formatRouteText(route.label);
      if (raw) return raw.includes('全部模型') ? raw : `${raw} · 全部模型`;
      return hLabel ? `${hLabel} · 全部模型` : '全部模型';
    }
    return formatRouteText(route.label) || hLabel;
  }

  if (catalog.length > 0 && harness) {
    const matched: CatalogModelChoice | undefined = catalogModelsFor(catalog, harness).find((m: CatalogModelChoice) => m.id === model);
    if (matched) {
      return `${hLabel} · ${matched.label}${effortSuffix}`;
    }
  }

  const rawLabel: string = formatRouteText(route.label);
  if (rawLabel) {
    if (effortSuffix && !TRAILING_EFFORT_RE.test(rawLabel)) return `${rawLabel}${effortSuffix}`;
    return rawLabel;
  }

  const mLabel: string = formatRouteSegment(model);
  return hLabel ? `${hLabel} · ${mLabel}${effortSuffix}` : `${mLabel}${effortSuffix}`;
}

/** 话题顶栏备用模型提示条文案：把“现用模型”置于前段优先展示，原模型与原因用全角逗号衔接不留多余空格 */
export function formatTopicFailoverBar(
  failover: TopicWorkerFailover,
  catalog: readonly ModelCatalogHarness[] = [],
): TopicFailoverSummary {
  const fromLabel: string = formatWorkerRoute(failover.from, catalog);
  const toLabel: string = formatWorkerRoute(failover.to, catalog);
  const reasonLabel: string = workerReasonWords(failover.reason, failover.reason_words);
  const lead = '已切到备用模型';
  const currentText = `现用 ${toLabel}`;
  const originText = `原 ${fromLabel}，因${reasonLabel}`;
  const summary = `${currentText} · ${originText}`;
  const fullTitle = `${failover.auto ? '已自动切到备用模型' : '已切到备用模型'}：${currentText}（${originText}）`;
  return { lead, fromLabel, toLabel, reasonLabel, currentText, originText, summary, fullTitle };
}

/** 失败恢复区「用备用模型接着做」的目标模型展示名（区分多供应商并保留供应商路由前缀） */
export function formatBackupTargetLabel(
  backup: TurnFailureBackup,
  catalog: readonly ModelCatalogHarness[] = [],
): string {
  return formatWorkerRoute(backup, catalog);
}

/** 开关写操作载荷（启用总开关或遇到安全拒答自动交接） */
export function workerSwitchPayload(kind: string, on: boolean): { what: 'row'; kind: string; option: 'on' | 'off' } {
  return { what: 'row', kind, option: on ? 'on' : 'off' };
}

/** 整份规则列表替换载荷（去除前端展示用 label，仅传协议字段，且将 default 预算归一为空串） */
export function workerRulesPayload(
  rules: readonly WorkerFailoverRule[],
  kind: string = DEFAULT_WORKER_FAILOVER_KINDS.rules,
): { what: 'row'; kind: string; option: string } {
  const wire = rules.map((r: WorkerFailoverRule) => ({
    from: { harness: r.from.harness.trim(), model: r.from.model.trim() },
    to: {
      harness: r.to.harness.trim(),
      model: r.to.model.trim(),
      effort: normalizeWorkerEffort(r.to.effort),
    },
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

/** 规则一侧的展示名：优先按模型目录多供应商格式化，未命中时保留路由前缀 */
export function formatRuleSide(
  side: { harness: string; model: string; effort?: string; label?: string },
  catalog: readonly ModelCatalogHarness[],
  isSource: boolean,
): string {
  return formatWorkerRoute(side, catalog, { isSource });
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

/** 检测一条已存规则对照当前目录是否存在失效项，用于在列表行内给温和提醒（不拦其他规则编辑） */
export function workerRuleIssue(
  rule: WorkerFailoverRule,
  catalog: readonly ModelCatalogHarness[],
): string | null {
  if (!catalog.length) return null;
  const fh: string = rule.from.harness.trim();
  const fm: string = rule.from.model.trim();
  const th: string = rule.to.harness.trim();
  const tm: string = rule.to.model.trim();
  const te: string = normalizeWorkerEffort(rule.to.effort);
  if (!catalog.some((h) => h.harness === fh)) return `原 Harness（${fh}）当前未启用，建议编辑或删除`;
  if (fm && !catalogModelsFor(catalog, fh).some((m) => m.id === fm)) return `原模型（${fm}）不在可用目录里，建议编辑或删除`;
  if (!catalog.some((h) => h.harness === th)) return `备用 Harness（${th}）当前未启用，建议编辑或删除`;
  const dstModel = catalogModelsFor(catalog, th).find((m) => m.id === tm);
  if (!dstModel) return `备用模型（${tm}）不在可用目录里，建议编辑或删除`;
  if (te && !dstModel.efforts.some((e) => e.value === te)) return `备用模型不支持思考预算「${te}」，建议编辑`;
  return null;
}

/** 校验当前正在编辑或新增的单条草稿规则：对照已有规则防重与模型目录，返回中文原因或 null（通过） */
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
  const te: string = normalizeWorkerEffort(draft.to.effort);
  if (!fh) return '请选择原模型的 Harness';
  if (!th) return '请选择备用模型的 Harness';
  if (!tm) return '请选择备用模型';
  if (fh === th && fm === tm) return '原模型和备用模型不能是同一个';
  const duplicate: boolean = existing.some(
    (r: WorkerFailoverRule, idx: number) => idx !== editIndex && r.from.harness.trim() === fh && r.from.model.trim() === fm,
  );
  if (duplicate) return '已有相同原模型的规则，请直接编辑原规则';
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

/** 校验整份规则列表（用于需要整表核验上限与每条合法性的场景） */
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

/** 过滤并格式化当前仍在冷却中的线路（保留多供应商区分与路由前缀） */
export function activeRestingRoutes(
  resting: readonly WorkerFailoverResting[] | undefined,
  nowSec: number,
  catalog: readonly ModelCatalogHarness[] = [],
): RestingRouteView[] {
  if (!Array.isArray(resting) || !resting.length) return [];
  return resting
    .filter((r: WorkerFailoverResting) => Number.isFinite(r.until) && r.until > nowSec)
    .sort((a: WorkerFailoverResting, b: WorkerFailoverResting) => a.until - b.until)
    .map((r: WorkerFailoverResting) => ({
      key: `${r.harness}:${r.model}:${r.code}`,
      label: formatWorkerRoute(r, catalog),
      reason: workerReasonWords(r.code),
      clock: whenWords(r.until),
      left: leftWords(r.until, nowSec),
      until: r.until,
    }));
}

/** 判断后端推送是否启用统一优先级列表模式（新版 Bridge 带 mode='priority' 或 chain 数组） */
export function isPriorityFailover(wf: SettingsWorkerFailover | undefined): boolean {
  return Boolean(wf && (wf.mode === 'priority' || Array.isArray(wf.chain)));
}

/** 读取统一优先级列表（优先取 wf.chain，缺省从旧 rules 目标去重推导） */
export function workerChainOf(wf: SettingsWorkerFailover | undefined): WorkerFailoverChainItem[] {
  if (!wf) return [];
  if (Array.isArray(wf.chain)) return wf.chain;
  const out: WorkerFailoverChainItem[] = [];
  const seen = new Set<string>();
  for (const rule of wf.rules ?? []) {
    const key = `${rule.to.harness}\0${rule.to.model}`;
    if (!rule.to.harness || !rule.to.model || seen.has(key)) continue;
    seen.add(key);
    out.push({
      harness: rule.to.harness,
      model: rule.to.model,
      effort: normalizeWorkerEffort(rule.to.effort),
      label: rule.to.label,
    });
  }
  return out;
}

/** 优先级列表单条展示名：与 ModelPicker 完全一致（Harness · 非自带供应商 · 模型 · 思考预算）。
 * 已失效的一条（带 notice）照 Covey 推来的 label 写，不拿目录重拼：目录里没有它，按空供应商去找会挂到别的供应商名下，失效标注也会丢 */
export function formatChainItem(
  item: WorkerFailoverChainItem,
  catalog: readonly ModelCatalogHarness[] = [],
): string {
  if (item.notice) return formatWorkerRoute(item);
  if (catalog.length > 0) {
    const formatted: string = formatCatalogRouteLine(catalog, item, '');
    if (formatted) return formatted;
  }
  return formatWorkerRoute(item, catalog);
}

/** 整份优先级列表写操作载荷（复用 bridge_worker_backup_rules，仅传 harness/model/effort） */
export function workerChainPayload(
  chain: readonly WorkerFailoverChainItem[],
  kind: string = DEFAULT_WORKER_FAILOVER_KINDS.rules,
): { what: 'row'; kind: string; option: string } {
  const wire = chain.map((item: WorkerFailoverChainItem) => ({
    harness: item.harness.trim(),
    model: item.model.trim(),
    effort: normalizeWorkerEffort(item.effort),
  }));
  return { what: 'row', kind, option: JSON.stringify(wire) };
}

/** 「补上可用备用」存成的列表：接在最后；已经排满就换掉最后一条管家和负责人用不上的（没有这样的条目就补不进去，返回 null） */
export function chainWithSuggested(
  chain: readonly WorkerFailoverChainItem[],
  suggest: { harness: string; model: string; effort: string } | undefined,
  maxChain: number,
): WorkerFailoverChainItem[] | null {
  if (!suggest) return null;
  const added: WorkerFailoverChainItem = { harness: suggest.harness, model: suggest.model, effort: normalizeWorkerEffort(suggest.effort) };
  if (chain.length < maxChain) return [...chain, added];
  const idx: number = chain.map((item: WorkerFailoverChainItem) => Boolean(item.scheduler_why)).lastIndexOf(true);
  return idx < 0 ? null : chain.map((item: WorkerFailoverChainItem, i: number) => (i === idx ? added : item));
}

/** 新增优先级条目时的默认草稿：从目录里挑第一个尚未加入列表的 (harness, provider, model) */
export function pickDefaultChainDraft(
  catalog: readonly ModelCatalogHarness[],
  existing: readonly WorkerFailoverChainItem[],
): WorkerFailoverChainItem | null {
  const used = new Set<string>(existing.map((x: WorkerFailoverChainItem) => `${x.harness.trim()}\0${x.model.trim()}`));
  let fallback: WorkerFailoverChainItem | null = null;
  for (const h of catalog) {
    for (const p of h.providers) {
      for (const m of p.models) {
        if (!m.id) continue;
        const candidate: WorkerFailoverChainItem = {
          harness: h.harness,
          provider: p.id,
          model: m.id,
          effort: normalizeWorkerEffort(m.default_effort),
        };
        if (!fallback) fallback = candidate;
        if (!used.has(`${h.harness}\0${m.id}`)) return candidate;
      }
    }
  }
  return fallback;
}

/** 检测优先级列表单条是否脱离当前可用目录（给行内温和提示，不阻挡编辑或删除其他项）；已失效的一条直接用 Covey 给的说明 */
export function chainItemIssue(
  item: WorkerFailoverChainItem,
  catalog: readonly ModelCatalogHarness[],
): string | null {
  if (item.notice) return item.notice;
  if (!catalog.length) return null;
  const h: string = item.harness.trim();
  const m: string = item.model.trim();
  const e: string = normalizeWorkerEffort(item.effort);
  if (!catalog.some((x) => x.harness === h)) return `Harness（${h}）当前未启用，建议编辑或删除`;
  const found = catalogModelsFor(catalog, h).find((x) => x.id === m);
  if (!found) return `模型（${m}）不在当前可用目录里，建议编辑或删除`;
  if (e && !found.efforts.some((ef) => ef.value === e)) return `该模型不支持思考预算「${e}」，建议编辑`;
  return null;
}

/** 校验单条优先级草稿：检查必填、防重、上限与目录合法性 */
export function validateChainDraft(
  draft: WorkerFailoverChainItem,
  existing: readonly WorkerFailoverChainItem[],
  catalog: readonly ModelCatalogHarness[],
  options: { editIndex?: number | null; maxChain?: number } = {},
): string | null {
  const editIndex: number | null = options.editIndex ?? null;
  const maxChain: number = options.maxChain ?? DEFAULT_MAX_CHAIN;
  if (editIndex === null && existing.length >= maxChain) {
    return `最多配置 ${maxChain} 条备用优先级，请先编辑或删掉已有项`;
  }
  const h: string = draft.harness.trim();
  const m: string = draft.model.trim();
  const e: string = normalizeWorkerEffort(draft.effort);
  if (!h) return '请选择 Harness';
  if (!m) return '请选择模型';
  const duplicate: boolean = existing.some(
    (item: WorkerFailoverChainItem, idx: number) =>
      idx !== editIndex && item.harness.trim() === h && item.model.trim() === m,
  );
  if (duplicate) return '该模型已在备用优先级列表中，无需重复添加';
  if (catalog.length > 0) {
    if (!catalog.some((x) => x.harness === h)) return `Harness（${h}）当前未启用`;
    const found = catalogModelsFor(catalog, h).find((x) => x.id === m);
    if (!found) return `模型（${m}）不在可用目录里`;
    if (e && !found.efforts.some((ef) => ef.value === e)) return `该模型不支持思考预算「${e}」`;
  }
  return null;
}

/** 优先级列表不可变移位（供上移 / 下移按钮使用） */
export function reorderChain(
  chain: readonly WorkerFailoverChainItem[],
  fromIndex: number,
  toIndex: number,
): WorkerFailoverChainItem[] {
  if (fromIndex === toIndex || fromIndex < 0 || toIndex < 0 || fromIndex >= chain.length || toIndex >= chain.length) {
    return [...chain];
  }
  const next: WorkerFailoverChainItem[] = [...chain];
  const [moved] = next.splice(fromIndex, 1);
  next.splice(toIndex, 0, moved);
  return next;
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
