/**
 * 插件中心纯逻辑（零 React/DOM 依赖，单测 web/scripts/plugins.test.mjs）：
 * 状态词与色相、角标聚合、列表排序、市场 5 态、源健康提示、单路径 SVG 二维码与 PNG 导出、
 * 脱敏高亮切分、受限 JSON Schema 表单校验与脏检查、URL 参数编解码。
 */
import type {
  ModelCatalogHarness,
  PluginAuthState,
  PluginCatalogItem,
  PluginCategory,
  PluginConfigFieldSchema,
  PluginConfigSchema,
  PluginDetailRow,
  PluginIndexData,
  PluginIndexItem,
  PluginMarketSourceMeta,
  PluginModelBinding,
  PluginRunStatus,
  PluginSecretMeta,
  PluginSettingsPageEntry,
  PluginWorkbenchEntry,
  SettingsData,
  SettingsTab,
} from '@shared/api.interface';
import { PLUGIN_ID_RE } from '@shared/api.interface';
import { TOPIC_COLORS } from './look.gen';
import { canDo } from './webOps';

export const PLUGINS_TAB: SettingsTab = { key: 'plugins', label: '插件' };
export const PLUGINS_TO = '/settings/plugins';

/** Bridge 声明支持 plugin_op 时才启用插件中心接口；旧 Bridge 降级展示温和升级提示，零红字报错。 */
export const pluginsSupported = (ops: readonly string[] | undefined): boolean => canDo(ops, 'plugin_op');

export type PluginTone = 'done' | 'run' | 'wait' | 'fail' | 'stop';

export interface PluginStatusMeta {
  label: string;
  tone: PluginTone;
  sub?: string;
}

/** 8 态运行状态灯（严守 docs/ui.md 词表，不出现退役词） */
export const PLUGIN_STATUS_META: Readonly<Record<PluginRunStatus, PluginStatusMeta>> = {
  running: { label: '运行中', tone: 'done' },
  stopped: { label: '按需就绪', tone: 'done', sub: '要用时自动启动' },
  starting: { label: '启动中', tone: 'run' },
  needs_setup: { label: '待配置', tone: 'wait' },
  disabled: { label: '已停用', tone: 'stop' },
  error: { label: '出错', tone: 'fail' },
  error_paused: { label: '已熔断暂停', tone: 'fail' },
  incompatible: { label: '暂不兼容', tone: 'fail' },
};

export const PLUGIN_AUTH_META: Readonly<Record<PluginAuthState, { label: string; tone: PluginTone }>> = {
  none: { label: '无需登录', tone: 'stop' },
  signed_in: { label: '已登录', tone: 'done' },
  signed_out: { label: '未登录', tone: 'wait' },
  pending: { label: '等待确认', tone: 'run' },
  expired: { label: '登录已失效', tone: 'wait' },
  error: { label: '登录异常', tone: 'fail' },
  unknown: { label: '状态未知', tone: 'stop' },
};

export const PLUGIN_SOURCE_LABEL: Readonly<Record<PluginIndexItem['source'], string>> = {
  builtin: '内置',
  official: '官方开源',
  private: '公司私有',
  local: '本地开发',
};

export const PLUGIN_CAP_LABEL: Readonly<Record<string, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  declarative: '对话工具',
  core_hook: '系统扩展',
  environment_adapter: '环境守护',
  acp_agent: '模型后端',
  quota_source: '额度查看',
  workbench: '工作台应用',
};

export const PLUGIN_CATEGORY_LABEL: Readonly<Record<string, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  tool: '工具与技能',
  agent: '模型与 Agent',
};

/** 插件中心的图标类别：市场索引的四类，加上不走 category 的环境守护（运行环境适配）和系统内置扩展 */
export type PluginKind = PluginCategory | 'environment' | 'extension';

export const PLUGIN_KIND_LABEL: Readonly<Record<PluginKind, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  tool: '工具与技能',
  agent: '模型与 Agent',
  environment: '环境守护',
  extension: '系统扩展',
};

/** 类别图标的底色，借话题身份色（只分清是哪类，不说状态），避开状态用的绿、橙、红；系统扩展不上色 */
export const PLUGIN_KIND_HUE: Readonly<Record<PluginKind, string | null>> = {
  channel: TOPIC_COLORS[6],
  connector: TOPIC_COLORS[5],
  tool: TOPIC_COLORS[10],
  agent: TOPIC_COLORS[9],
  environment: TOPIC_COLORS[11],
  extension: null,
};

/**
 * 插件属于哪一类（决定图标）。市场卡片用索引里的 category；已装列表和详情页没有这个字段，按能力推，
 * 顺序同市场构建时的缺省推断：渠道 > 模型 > 连接器 > 工具。运行环境适配和系统内置扩展先于 category 判断。
 */
export function pluginKindOf(
  item: Pick<PluginIndexItem, 'source' | 'version' | 'capabilities'> & { category?: PluginCategory },
): PluginKind {
  const caps: readonly string[] = item.capabilities ?? [];
  if (caps.includes('environment_adapter')) return 'environment';
  if (isBuiltinExtension(item)) return 'extension';
  if (item.category && item.category in PLUGIN_CATEGORY_LABEL) return item.category;
  if (caps.includes('channel')) return 'channel';
  if (caps.includes('acp_agent')) return 'agent';
  if (caps.includes('connector')) return 'connector';
  return 'tool';
}

/** 市场卡片底栏能力标签优先级（排除 core_hook 系统扩展，只挑用户最关心的核心能力） */
const CARD_CAP_PRIORITY: readonly string[] = [
  'channel',
  'workbench',
  'acp_agent',
  'declarative',
  'quota_source',
  'connector',
  'environment_adapter',
];

/** 将发布方英文标识映射为自然中文，避免直接露开发包名 */
export function formatPluginPublisher(
  publisher: string | undefined,
  source?: PluginIndexItem['source'],
): string {
  const clean: string = String(publisher ?? '').trim();
  const low: string = clean.toLowerCase();
  if (low === 'covey internal') return '公司内部';
  if (low === 'covey' || low === 'covey official') return 'Covey 官方';
  if (clean) return clean;
  if (source === 'official') return 'Covey 官方';
  if (source === 'private') return '公司内部';
  if (source === 'builtin') return '系统内置';
  if (source === 'local') return '本地开发';
  return '';
}

/** 挑选插件展示用的核心能力标签：修掉无 inbox 却乱贴收件箱的错配，并限制单卡最多展示 N 个 */
export function pickPluginCardCaps(
  item: Pick<PluginIndexItem, 'capabilities'> & {
    has_inbox?: boolean;
    workbench?: PluginWorkbenchEntry[];
  },
  limit = 2,
): string[] {
  const rawCaps: readonly string[] = item.capabilities ?? [];
  const hasChannel: boolean = rawCaps.includes('channel');
  const hasInbox: boolean = item.has_inbox === true
    || Boolean(item.workbench?.some((w: PluginWorkbenchEntry) => w.template === 'inbox_source'));
  const hasImChat: boolean = Boolean(item.workbench?.some((w: PluginWorkbenchEntry) => w.template === 'im_chat'));

  const ordered: string[] = [
    ...CARD_CAP_PRIORITY.filter((c: string) => rawCaps.includes(c as PluginIndexItem['capabilities'][number])),
    ...rawCaps.filter((c: string) => c !== 'core_hook' && !CARD_CAP_PRIORITY.includes(c)),
  ];

  const labels: string[] = [];
  for (const cap of ordered) {
    if (cap === 'core_hook') continue;
    let label: string = PLUGIN_CAP_LABEL[cap] ?? cap;
    if (cap === 'connector') {
      if (hasInbox) label = '收件箱';
      else if (hasChannel) continue;
      else label = '连接器';
    } else if (cap === 'workbench' && hasImChat) {
      label = '工作台聊天';
    }
    if (label && !labels.includes(label)) labels.push(label);
    if (labels.length >= limit) break;
  }
  return labels;
}

/** 判断条目是否为随系统版本自带的内置扩展（而非从插件市场安装的插件） */
export function isBuiltinExtension(
  item: Pick<PluginIndexItem, 'source' | 'version' | 'capabilities'>,
): boolean {
  return item.source === 'builtin'
    || item.version === 'bundled'
    || item.capabilities.includes('core_hook');
}

/** 将已装列表拆成「已安装插件」与「系统内置扩展」两段，段内均保持需介入置顶排序 */
export function splitInstalledPlugins(items: readonly PluginIndexItem[]): {
  installed: PluginIndexItem[];
  builtin: PluginIndexItem[];
} {
  const sorted: PluginIndexItem[] = sortInstalledPlugins(items);
  const installed: PluginIndexItem[] = [];
  const builtin: PluginIndexItem[] = [];
  for (const item of sorted) {
    if (isBuiltinExtension(item)) builtin.push(item);
    else installed.push(item);
  }
  return { installed, builtin };
}

const GENERIC_STATUS_NOTES: ReadonlySet<string> = new Set([
  '随系统版本加载',
  '运行环境适配（随当前运行环境托管）',
  '已停用（运行环境适配）',
  '已停用（切换后需平滑重启生效）',
  '纯声明式技能包（零常驻进程）',
  '要用时自动启动',
]);

/** 列表行副标题：永远优先展示大白话功能简介 item.summary，绝不被样板 status_note 覆盖 */
export function pluginRowSummary(
  item: Pick<PluginIndexItem, 'summary' | 'status_note' | 'status'>,
): string {
  const sum: string = String(item.summary ?? '').trim();
  if (sum) return sum;
  const note: string = String(item.status_note ?? '').trim();
  if (note && !GENERIC_STATUS_NOTES.has(note)) return note;
  return PLUGIN_STATUS_META[item.status]?.sub ?? '';
}

/** 列表行次要状态提示（如登录账号、异常原因、停用待重启），过滤掉空洞样板句 */
export function pluginRowStateHint(
  item: Pick<PluginIndexItem, 'status' | 'status_note' | 'auth_account' | 'summary'> & Partial<Pick<PluginIndexItem, 'attention' | 'attention_note'>>,
): { text: string; tone: PluginTone } | null {
  const sum: string = String(item.summary ?? '').trim();
  const rawNote: string = String(item.status_note ?? '').trim();
  const note: string = rawNote && !GENERIC_STATUS_NOTES.has(rawNote) && rawNote !== sum ? rawNote : '';
  const attention: string = String(item.attention_note ?? '').trim();

  // 待处理的插件行上直接写为什么（索引里的 attention_note），不让人点进去猜
  if (attention && item.attention) {
    return { text: attention, tone: item.status === 'error' || item.status === 'error_paused' ? 'fail' : 'wait' };
  }
  if (item.status === 'error' || item.status === 'error_paused' || item.status === 'incompatible') {
    if (note) return { text: note, tone: 'fail' };
  }
  if (item.status === 'needs_setup' && note) {
    return { text: note, tone: 'wait' };
  }
  if (item.auth_account) {
    return { text: `已登录：${item.auth_account}`, tone: 'stop' };
  }
  if (note) {
    return { text: note, tone: PLUGIN_STATUS_META[item.status]?.tone ?? 'stop' };
  }
  return null;
}

/** 系统内置扩展行内提示标：彻底移除「随系统版本」「内置」「系统扩展」三连标，仅在特殊项留最多 1 个有效标 */
export function builtinRowBadge(
  item: Pick<PluginIndexItem, 'id' | 'name' | 'summary' | 'source' | 'capabilities'>,
): { label: string; tone: 'neutral' | 'wait' } | null {
  if (item.capabilities.includes('environment_adapter')) {
    return { label: '不可停用', tone: 'neutral' };
  }
  if (/(?:^|[_-])legacy$/iu.test(item.id) || /过渡|旧版/u.test(item.name)) {
    return { label: '过渡旧版', tone: 'wait' };
  }
  if (/个人专属|专属/u.test(`${item.name} ${item.summary}`)) {
    return { label: '个人专属', tone: 'neutral' };
  }
  if (item.source === 'local') {
    return { label: '本地扩展', tone: 'neutral' };
  }
  return null;
}

export interface MarketSourceOption {
  value: string;
  label: string;
  compactLabel: string;
}

/** 桌面端来源分段控件允许的最大市场源数量；超过 3 个来源自动切换为紧凑下拉 */
export const MARKET_SOURCE_SEG_MAX_MARKETS = 3;

/** 生成市场来源筛选项；仅有 0/1 个来源时返回空数组（隐藏来源筛选器） */
export function buildMarketSourceOptions(
  markets: readonly PluginMarketSourceMeta[],
): MarketSourceOption[] {
  if (markets.length <= 1) return [];
  const hasOfficial: boolean = markets.some((m: PluginMarketSourceMeta) => m.kind === 'official');
  const hasPrivate: boolean = markets.some((m: PluginMarketSourceMeta) => m.kind === 'private');
  if (markets.length === 2 && hasOfficial && hasPrivate) {
    return [
      { value: 'all', label: '全部', compactLabel: '全部来源' },
      { value: 'official', label: '官方开源', compactLabel: '官方开源' },
      { value: 'private', label: '公司私有', compactLabel: '公司私有' },
    ];
  }
  return [
    { value: 'all', label: '全部', compactLabel: '全部来源' },
    ...markets.map((m: PluginMarketSourceMeta) => ({
      value: m.id,
      label: m.name,
      compactLabel: m.name,
    })),
  ];
}

/** 解析当前 URL source 参数对应的激活选项值，兼容 official/private 与具体 market_id */
export function resolveMarketSourceValue(
  source: string,
  markets: readonly PluginMarketSourceMeta[],
  options: readonly MarketSourceOption[],
): string {
  if (!source || source === 'all') return 'all';
  if (options.some((o: MarketSourceOption) => o.value === source)) return source;
  if (source === 'official' || source === 'private') {
    const matched = markets.find((m: PluginMarketSourceMeta) => m.kind === source);
    if (matched && options.some((o: MarketSourceOption) => o.value === matched.id)) return matched.id;
  }
  const byId = markets.find((m: PluginMarketSourceMeta) => m.id === source);
  if (byId && options.some((o: MarketSourceOption) => o.value === byId.kind)) return byId.kind;
  return 'all';
}

/** 筛选栏来源控件形态：手机端始终紧凑下拉，桌面端来源超过 3 个时自动切紧凑下拉，否则为分段切换 */
export function shouldUseSourceSelect(
  markets: readonly PluginMarketSourceMeta[],
  isDesktop: boolean,
): boolean {
  if (!isDesktop) return true;
  return markets.length > MARKET_SOURCE_SEG_MAX_MARKETS;
}

export interface MarketSourceTrustInfo {
  label: string;
  icon: 'shield' | 'lock' | 'store';
}

/** 顶栏市场来源可信状态：如实展示哈希校验/随版内置/校验未通过，不再写死虚假「已验签」 */
export function marketSourceTrustInfo(source: PluginMarketSourceMeta): MarketSourceTrustInfo {
  if (
    source.quarantined
    || (source.kind === 'official' && (source.signature === 'invalid' || source.signature === 'key_changed'))
  ) {
    return { label: '校验未通过', icon: 'lock' };
  }
  const extra = source as PluginMarketSourceMeta & { trust_label?: string };
  if (typeof extra.trust_label === 'string' && extra.trust_label.trim()) {
    return {
      label: extra.trust_label.trim(),
      icon: source.kind === 'official' ? 'shield' : 'store',
    };
  }
  const hasCache: boolean = Boolean(source.synced_at || source.count > 0);
  if (source.kind === 'official') {
    return { label: hasCache ? '哈希校验' : '待同步', icon: 'shield' };
  }
  return { label: hasCache ? '随版内置' : '待同步', icon: 'store' };
}

/** 空缓存无筛选进入商店时自动触发一次 market_sync（会话内仅一次，防死循环） */
export function shouldAutoSyncEmptyMarket(opts: {
  supported: boolean;
  offline: boolean;
  view: 'installed' | 'market';
  catalogLoaded: boolean;
  catalogItemCount: number;
  hasFilter: boolean;
  alreadyAttempted: boolean;
  busy: boolean;
}): boolean {
  return opts.supported
    && !opts.offline
    && opts.view === 'market'
    && opts.catalogLoaded
    && opts.catalogItemCount === 0
    && !opts.hasFilter
    && !opts.alreadyAttempted
    && !opts.busy;
}

export interface MarketEmptyStateInfo {
  kind: 'syncing' | 'unsynced' | 'no_match';
  title: string;
  detail: string;
  actionLabel?: string;
}

/** 商店空列表文案分流：区分正在同步、目录缓存为空与筛选无命中，不再误报“没有找到匹配的插件” */
export function marketEmptyState(opts: {
  totalCount: number;
  hasFilter: boolean;
  syncing: boolean;
  offline: boolean;
}): MarketEmptyStateInfo {
  if (opts.syncing) {
    return {
      kind: 'syncing',
      title: '正在同步插件目录…',
      detail: '正在拉取最新插件目录，请稍候。',
    };
  }
  if (opts.totalCount === 0) {
    return {
      kind: 'unsynced',
      title: '插件目录还没有同步',
      detail: opts.offline
        ? '当前连不上本机 Bridge，恢复连接后再点右上角「刷新目录」获取。'
        : '目录缓存还是空的，点下方「刷新目录」或右上角按钮即可拉取最新插件清单。',
      actionLabel: '刷新目录',
    };
  }
  return {
    kind: 'no_match',
    title: '没有找到匹配的插件',
    detail: opts.hasFilter
      ? '换个关键词，或重置来源与分类筛选试试。'
      : '当前目录下暂时没有可显示的插件。',
    actionLabel: opts.hasFilter ? '重置筛选' : undefined,
  };
}

/** 格式化插件版本号：仅数字开头加 v，bundled 显示「随系统版本」，其他原样返回 */
export function formatPluginVersion(version: string): string {
  const clean: string = String(version ?? '').trim();
  if (!clean) return '';
  if (clean === 'bundled') return '随系统版本';
  return /^\d/u.test(clean) ? `v${clean}` : clean;
}

export const PLUGIN_STEP_LABEL: Readonly<Record<string, string>> = {
  download: '下载安装包',
  verify: '校验 SHA-256',
  unpack: '解包检查',
  check: '检查运行环境',
  install: '落位安装',
  start: '启动插件进程',
  stop: '停止插件进程',
  remove: '移除文件',
};

const ATTENTION_STATUSES: ReadonlySet<PluginRunStatus> = new Set([
  'needs_setup',
  'error',
  'error_paused',
  'incompatible',
]);

/** 单个插件是否需要用户介入（计入左栏角标，同一插件去重只计 1 次） */
export function pluginNeedsAttention(item: Pick<PluginIndexItem, 'attention' | 'status' | 'auth_state' | 'upgrade_state'>): boolean {
  if (item.attention) return true;
  if (ATTENTION_STATUSES.has(item.status)) return true;
  if (item.auth_state === 'expired' || item.auth_state === 'error') return true;
  return item.upgrade_state === 'needs_permission';
}

/** 聚合待处理插件数：优先按 items 逐条去重实算，items 为空时回退索引 attention_count */
export function pluginsAttentionCount(index: PluginIndexData | null | undefined): number {
  if (!index) return 0;
  if (Array.isArray(index.items) && index.items.length > 0) {
    let n = 0;
    for (const item of index.items) {
      if (pluginNeedsAttention(item)) n += 1;
    }
    return n;
  }
  return typeof index.attention_count === 'number' && index.attention_count > 0 ? index.attention_count : 0;
}

/** 手机设置首页「插件」副文案 */
export function pluginsHomeSummary(index: PluginIndexData | null | undefined): string {
  if (!index || !Array.isArray(index.items)) return '';
  const { installed, builtin } = splitInstalledPlugins(index.items);
  const attn: number = pluginsAttentionCount(index);
  if (!installed.length && !builtin.length) return '还没有安装';
  if (!installed.length) {
    return attn > 0 ? `${attn} 个待处理` : `内置 ${builtin.length} 个扩展`;
  }
  return attn > 0 ? `已装 ${installed.length} 个 · ${attn} 个待处理` : `已装 ${installed.length} 个`;
}

/** 已装列表排序：需介入置顶 → 运行中/启动中/按需就绪 → 已停用；同组按名称排 */
function sortRank(item: PluginIndexItem): number {
  if (pluginNeedsAttention(item)) return 0;
  if (item.status === 'running' || item.status === 'starting' || item.status === 'stopped') return 1;
  return 2;
}

export function sortInstalledPlugins(items: readonly PluginIndexItem[]): PluginIndexItem[] {
  return [...items].sort((a: PluginIndexItem, b: PluginIndexItem) => {
    const diff: number = sortRank(a) - sortRank(b);
    if (diff !== 0) return diff;
    return a.name.localeCompare(b.name, 'zh-CN');
  });
}

/**
 * 字符串枚举用分段按钮还是下拉：选项少且每个都短时才用分段按钮；
 * 选项文字一长，分段按钮会把左边的标题挤成一字一行，改用下拉。
 */
export function enumControlKind(labels: readonly string[]): 'seg' | 'select' {
  if (labels.length > 4) return 'select';
  const total: number = labels.reduce((n: number, l: string) => n + l.length, 0);
  return labels.every((l: string) => l.length <= 4) && total <= 12 ? 'seg' : 'select';
}

/** 配置字段当前值说成一句短话：枚举取它的中文名，开关说开或关，模型没选说“跟随默认”，别的空值说“未填” */
export function configValueWords(
  field: Pick<PluginConfigFieldSchema, 'type' | 'format' | 'enum' | 'enum_labels' | 'oneOf' | 'default'>,
  value: unknown,
  modelLabel?: (id: string) => string,
): string {
  const v: unknown = value !== undefined ? value : field.default;
  const isModel: boolean = field.format === 'model' || field.format === 'model_binding';
  if (field.type === 'boolean') return v ? '开' : '关';
  if (v === undefined || v === null || v === '') return isModel ? '跟随默认' : '未填';
  if (typeof v === 'string') {
    const one = field.oneOf?.find((o) => o.const === v);
    if (one) return one.title || v;
    if (field.enum_labels?.[v]) return field.enum_labels[v];
    return modelLabel && isModel ? modelLabel(v) : v;
  }
  if (typeof v === 'number') return String(v);
  if (Array.isArray(v)) return v.length ? `${v.length} 项` : '未填';
  if (typeof v === 'object') {
    const model: unknown = (v as Record<string, unknown>).model;
    return typeof model === 'string' && model ? (modelLabel ? modelLabel(model) : model) : '跟随默认';
  }
  return '未填';
}

/** 详情页一行内联配置的摘要：“前缀 /agent · 默认模型 X” */
export function detailRowSummary(
  row: PluginDetailRow,
  schema: PluginConfigSchema | undefined,
  values: Record<string, unknown>,
  modelLabel?: (id: string) => string,
): string {
  const parts: string[] = [];
  for (const path of row.fields) {
    const field: PluginConfigFieldSchema | undefined = schemaFieldAt(schema, path);
    if (!field) continue;
    parts.push(`${field.title || path} ${configValueWords(field, readConfigPath(values, path), modelLabel)}`);
  }
  return parts.join(' · ');
}

/** 配置 Schema 里“键”或“分组.键”处的字段 */
export function schemaFieldAt(schema: PluginConfigSchema | undefined, path: string): PluginConfigFieldSchema | undefined {
  const [head, tail] = path.split('.', 2);
  const top: PluginConfigFieldSchema | undefined = schema?.properties?.[head];
  if (!tail) return top;
  return top?.properties?.[tail];
}

/** 市场条目 5 种安装态 */
export type MarketCardState = 'install' | 'upgrade' | 'installed' | 'elsewhere' | 'problem';

export function marketCardState(
  item: Pick<PluginCatalogItem, 'id' | 'version' | 'incompatible_reason' | 'managed_elsewhere'>,
  installed: PluginIndexItem | undefined,
): { state: MarketCardState; reason?: string } {
  if (item.incompatible_reason) {
    return { state: 'problem', reason: item.incompatible_reason };
  }
  if (item.managed_elsewhere) {
    return { state: 'elsewhere' };
  }
  if (!installed) return { state: 'install' };
  if (installed.source === 'builtin' || installed.source === 'local') {
    return { state: 'elsewhere' };
  }
  if (installed.upgradable_to || installed.version !== item.version) {
    return { state: 'upgrade' };
  }
  return { state: 'installed' };
}

export interface MarketSourceBanner {
  tone: 'fail' | 'wait' | 'neutral';
  text: string;
  locked: boolean;
  retryable: boolean;
}

/** 源健康分级提示：官方源验签失败红条锁死，断网中性灰提示允许缓存，私有源报错琥珀可重试 */
export function marketSourceBanner(source: PluginMarketSourceMeta): MarketSourceBanner | null {
  if (source.quarantined || (source.kind === 'official' && (source.signature === 'invalid' || source.signature === 'key_changed'))) {
    return {
      tone: 'fail',
      text: `${source.name}签名校验未通过，已暂时禁止从该源安装`,
      locked: true,
      retryable: true,
    };
  }
  if (source.error) {
    if (source.kind === 'official') {
      return {
        tone: 'neutral',
        text: `${source.name}刷新没成功，先看缓存目录（${source.error}）`,
        locked: false,
        retryable: true,
      };
    }
    return {
      tone: 'wait',
      text: `${source.name}暂时拉不到：${source.error}`,
      locked: false,
      retryable: true,
    };
  }
  return null;
}

/** 市场筛选（来源、分类或能力、搜索词） */
export function filterMarketItems(
  items: readonly PluginCatalogItem[],
  opts: { source?: string; cat?: string; q?: string },
): PluginCatalogItem[] {
  const src: string = (opts.source ?? '').trim();
  const cat: string = (opts.cat ?? '').trim();
  const terms: string[] = (opts.q ?? '').toLowerCase().trim().split(/\s+/u).filter(Boolean);
  return items.filter((it: PluginCatalogItem) => {
    if (src && src !== 'all' && it.source !== src && it.market_id !== src) return false;
    if (cat && cat !== 'all') {
      const byCat: boolean = it.category === cat;
      const byCap: boolean = it.capabilities.includes(cat as PluginIndexItem['capabilities'][number])
        || (cat === 'agent' && it.capabilities.includes('acp_agent'))
        || (cat === 'tool' && it.capabilities.includes('declarative') && !it.capabilities.includes('channel'));
      if (!byCat && !byCap) return false;
    }
    if (!terms.length) return true;
    const hay: string = [
      it.id,
      it.name,
      it.summary,
      it.publisher,
      formatPluginPublisher(it.publisher, it.source),
      PLUGIN_CATEGORY_LABEL[it.category] ?? it.category,
      ...it.capabilities.map((c) => PLUGIN_CAP_LABEL[c] ?? c),
      ...pickPluginCardCaps(it, 6),
    ].join(' ').toLowerCase();
    return terms.every((t: string) => hay.includes(t));
  });
}

/** 仅放行 https:// 外链（插件主页、原应用会话链接） */
export function safeHttpsUrl(raw: string | undefined | null): string | null {
  if (!raw || typeof raw !== 'string') return null;
  const trimmed: string = raw.trim();
  if (!/^https:\/\/[^\s]+$/iu.test(trimmed)) return null;
  try {
    const u = new URL(trimmed);
    return u.protocol === 'https:' ? u.href : null;
  } catch {
    return null;
  }
}

/** 校验插件 ID 合法性 */
export const isValidPluginId = (id: string | undefined): id is string =>
  typeof id === 'string' && PLUGIN_ID_RE.test(id);

const CRC_TABLE: Uint32Array = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (const b of bytes) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Uint8Array): Uint8Array {
  const out = new Uint8Array(12 + data.length);
  const view = new DataView(out.buffer);
  view.setUint32(0, data.length);
  for (let i = 0; i < 4; i += 1) out[4 + i] = type.charCodeAt(i);
  out.set(data, 8);
  view.setUint32(8 + data.length, crc32(out.subarray(4, 8 + data.length)));
  return out;
}

/** zlib 包一层不压缩的 deflate 块：二维码图只有几十 KB，不值得为压缩引依赖 */
function zlibStored(raw: Uint8Array): Uint8Array {
  const blocks: number = Math.max(1, Math.ceil(raw.length / 65535));
  const out = new Uint8Array(2 + raw.length + blocks * 5 + 4);
  out[0] = 0x78;
  out[1] = 0x01;
  let at = 2;
  for (let i = 0; i < blocks; i += 1) {
    const part: Uint8Array = raw.subarray(i * 65535, Math.min(raw.length, (i + 1) * 65535));
    out[at] = i === blocks - 1 ? 1 : 0;
    out[at + 1] = part.length & 0xff;
    out[at + 2] = part.length >>> 8;
    out[at + 3] = ~part.length & 0xff;
    out[at + 4] = (~part.length >>> 8) & 0xff;
    out.set(part, at + 5);
    at += 5 + part.length;
  }
  let a = 1;
  let b = 0;
  for (const byte of raw) {
    a = (a + byte) % 65521;
    b = (b + a) % 65521;
  }
  new DataView(out.buffer).setUint32(at, ((b << 16) | a) >>> 0);
  return out;
}

/**
 * 把 0/1 字符串点阵画成黑白 PNG 字节（每模块 scale 像素，四周 quiet 模块白边）。
 * 纯代码编码、不靠 canvas：手机上长按能存图、能识别，单测里也能核对是合法 PNG。
 */
export function qrPngBytes(rows: readonly string[], scale = 12, quiet = 2): Uint8Array<ArrayBuffer> {
  const n: number = rows.length;
  const size: number = Math.max(1, (n + quiet * 2) * scale);
  const stride: number = Math.ceil(size / 8);
  const raw = new Uint8Array((stride + 1) * size).fill(0xff);
  for (let y = 0; y < size; y += 1) {
    const line: number = y * (stride + 1);
    raw[line] = 0; // 每行开头的过滤方式：不过滤
    const row: string = rows[Math.floor(y / scale) - quiet] ?? '';
    for (let x = 0; x < size; x += 1) {
      if (row[Math.floor(x / scale) - quiet] !== '1') continue;
      raw[line + 1 + (x >> 3)] &= ~(0x80 >> (x & 7));
    }
  }
  const header = new Uint8Array(13);
  const hv = new DataView(header.buffer);
  hv.setUint32(0, size);
  hv.setUint32(4, size);
  header[8] = 1; // 1 位灰度：0 黑 1 白
  header[9] = 0;
  const parts: Uint8Array[] = [
    new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', header),
    pngChunk('IDAT', zlibStored(raw)),
    pngChunk('IEND', new Uint8Array(0)),
  ];
  const out: Uint8Array<ArrayBuffer> = new Uint8Array(parts.reduce((sum: number, part: Uint8Array) => sum + part.length, 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.length;
  }
  return out;
}

/** 二维码 PNG 的 data URL，给 <img> 直接显示 */
export function qrPngDataUrl(rows: readonly string[], scale = 12, quiet = 2): string {
  const bytes: Uint8Array = qrPngBytes(rows, scale, quiet);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return `data:image/png;base64,${btoa(bin)}`;
}

export type SavePngOutcome = 'downloaded' | 'shared' | 'cancelled' | 'manual';

/**
 * 保存一张 PNG：电脑上用 blob 链接下载；手机上能分享文件的调系统分享（存进相册），
 * 不能的（不少内嵌 WebView）返回 manual，让页面提示长按图片保存。
 * 不对 data: 链接点 download：iOS Safari 和内嵌 WebView 会存成一个叫 data 的文件。
 * 要在点击回调里同步调用：系统分享要求还在用户这次点击里。
 */
export function savePngFile(bytes: Uint8Array<ArrayBuffer>, filename: string, desktop: boolean): Promise<SavePngOutcome> {
  const blob = new Blob([bytes], { type: 'image/png' });
  if (!desktop) {
    const file = new File([blob], filename, { type: 'image/png' });
    if (typeof navigator.share !== 'function' || !navigator.canShare?.({ files: [file] })) {
      return Promise.resolve('manual');
    }
    return navigator.share({ files: [file] }).then(
      (): SavePngOutcome => 'shared',
      (err: unknown): SavePngOutcome => (err instanceof Error && err.name === 'AbortError' ? 'cancelled' : 'manual'),
    );
  }
  const href: string = URL.createObjectURL(blob);
  const a: HTMLAnchorElement = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 30_000);
  return Promise.resolve('downloaded');
}

/** 把含 *** 脱敏标记的日志行拆成纯 React 片段，绝不拼接 HTML */
export function splitRedactedText(text: string): Array<{ text: string; redacted: boolean }> {
  if (!text) return [];
  const parts: string[] = text.split(/(\*{3,})/u);
  const out: Array<{ text: string; redacted: boolean }> = [];
  for (const part of parts) {
    if (!part) continue;
    out.push({ text: part, redacted: /^\*{3,}$/u.test(part) });
  }
  return out;
}

/** 格式化时间戳（秒、毫秒、ISO 串或 HH:mm:ss）为 HH:mm:ss（日志抽屉行首） */
export function formatLogClock(at: string | number): string {
  if (typeof at === 'string') {
    const trimmed: string = at.trim();
    if (/^\d{2}:\d{2}:\d{2}$/u.test(trimmed)) return trimmed;
    const parsed: number = Date.parse(trimmed);
    if (!Number.isFinite(parsed)) return trimmed || '--:--:--';
    const d = new Date(parsed);
    const pad = (v: number): string => String(v).padStart(2, '0');
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  const ms: number = at > 1e12 ? at : at * 1000;
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return '--:--:--';
  const pad = (v: number): string => String(v).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 稳定比较两份受限配置草稿是否发生改动（深比较对象/数组/基本值） */
function stableEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v: unknown, i: number) => stableEqual(v, b[i]));
  }
  if (typeof a === 'object' && typeof b === 'object' && !Array.isArray(a) && !Array.isArray(b)) {
    const ao = a as Record<string, unknown>;
    const bo = b as Record<string, unknown>;
    const aKeys: string[] = Object.keys(ao).filter((k: string) => ao[k] !== undefined);
    const bKeys: string[] = Object.keys(bo).filter((k: string) => bo[k] !== undefined);
    if (aKeys.length !== bKeys.length) return false;
    return aKeys.every((k: string) => stableEqual(ao[k], bo[k]));
  }
  return false;
}

export function isConfigDirty(saved: Record<string, unknown>, draft: Record<string, unknown>): boolean {
  return !stableEqual(saved, draft);
}

/** 深拷贝普通配置值（用于编辑草稿与还原） */
export function cloneConfigValues(values: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(values)) {
    if (Array.isArray(v)) out[k] = [...v];
    else if (v && typeof v === 'object') out[k] = cloneConfigValues(v as Record<string, unknown>);
    else out[k] = v;
  }
  return out;
}

/** 读取点分隔路径（支持顶层 1 层 object 分组字段如 "agent.prefix"） */
export function readConfigPath(values: Record<string, unknown>, path: string): unknown {
  const dot: number = path.indexOf('.');
  if (dot < 0) return values[path];
  const group: string = path.slice(0, dot);
  const key: string = path.slice(dot + 1);
  const sub = values[group];
  return sub && typeof sub === 'object' && !Array.isArray(sub) ? (sub as Record<string, unknown>)[key] : undefined;
}

/** 写入点分隔路径（返回新对象） */
export function writeConfigPath(values: Record<string, unknown>, path: string, nextVal: unknown): Record<string, unknown> {
  const dot: number = path.indexOf('.');
  if (dot < 0) return { ...values, [path]: nextVal };
  const group: string = path.slice(0, dot);
  const key: string = path.slice(dot + 1);
  const prev = values[group];
  const prevObj: Record<string, unknown> = prev && typeof prev === 'object' && !Array.isArray(prev)
    ? (prev as Record<string, unknown>)
    : {};
  return { ...values, [group]: { ...prevObj, [key]: nextVal } };
}

/** 按受限 JSON Schema 对字段做前端预检，返回 { fieldPath: 中文报错 } */
function validateField(
  path: string,
  field: PluginConfigFieldSchema,
  val: unknown,
  required: boolean,
  errors: Record<string, string>,
): void {
  const empty: boolean = val === undefined
    || val === null
    || val === ''
    || (Array.isArray(val) && val.length === 0)
    || (field.format === 'model_binding'
      && typeof val === 'object'
      && !Array.isArray(val)
      && Object.values(val as Record<string, unknown>).every((v) => !String(v ?? '').trim()));
  if (empty) {
    if (required) errors[path] = `请填写${field.title || path}`;
    return;
  }
  if (field.type === 'string') {
    const s: string = typeof val === 'string' ? val : String(val);
    if (typeof field.min_length === 'number' && s.length < field.min_length) {
      errors[path] = `至少需要 ${field.min_length} 个字`;
      return;
    }
    if (typeof field.max_length === 'number' && s.length > field.max_length) {
      errors[path] = `最多 ${field.max_length} 个字`;
      return;
    }
    if (field.format === 'uri' && !/^https?:\/\/[^\s]+$/iu.test(s.trim())) {
      errors[path] = '请填写完整的 http:// 或 https:// 地址';
      return;
    }
    if (field.format === 'email' && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/u.test(s.trim())) {
      errors[path] = '邮箱格式不对';
      return;
    }
    if (field.pattern) {
      try {
        if (!new RegExp(field.pattern, 'u').test(s)) {
          errors[path] = '格式不符合要求';
          return;
        }
      } catch {
        /* 忽略非法正则 */
      }
    }
  } else if (field.type === 'number' || field.type === 'integer') {
    const n: number = typeof val === 'number' ? val : Number(val);
    if (!Number.isFinite(n)) {
      errors[path] = '请填写数字';
      return;
    }
    if (field.type === 'integer' && !Number.isInteger(n)) {
      errors[path] = '请填写整数';
      return;
    }
    if (typeof field.minimum === 'number' && n < field.minimum) {
      errors[path] = `不能小于 ${field.minimum}`;
      return;
    }
    if (typeof field.maximum === 'number' && n > field.maximum) {
      errors[path] = `不能大于 ${field.maximum}`;
      return;
    }
  }
}

export function validateConfigSchema(
  schema: PluginConfigSchema | undefined,
  draft: Record<string, unknown>,
): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!schema?.properties) return errors;
  const topReq = new Set<string>(schema.required ?? []);
  for (const [k, field] of Object.entries(schema.properties)) {
    if (field.type === 'object' && field.format !== 'model_binding' && field.properties) {
      const subReq = new Set<string>(field.required ?? []);
      const subVal = draft[k];
      const subObj: Record<string, unknown> = subVal && typeof subVal === 'object' && !Array.isArray(subVal)
        ? (subVal as Record<string, unknown>)
        : {};
      for (const [sk, sf] of Object.entries(field.properties)) {
        validateField(`${k}.${sk}`, sf, subObj[sk], subReq.has(sk), errors);
      }
    } else {
      validateField(k, field, draft[k], topReq.has(k), errors);
    }
  }
  return errors;
}

/** 找出因上游 URL 等绑定字段修改而将触发 SetConfigClearing 的已设置密钥 */
export function clearedSecretsForChanges(
  secrets: readonly PluginSecretMeta[],
  saved: Record<string, unknown>,
  draft: Record<string, unknown>,
  schema?: PluginConfigSchema,
): PluginSecretMeta[] {
  const byName = new Map<string, PluginSecretMeta>(secrets.map((s: PluginSecretMeta) => [s.name, s]));
  const hit = new Map<string, PluginSecretMeta>();

  for (const s of secrets) {
    if (!s.set || !s.bound_url_field) continue;
    if (!stableEqual(readConfigPath(saved, s.bound_url_field), readConfigPath(draft, s.bound_url_field))) {
      hit.set(s.name, s);
    }
  }

  const checkField = (path: string, field: PluginConfigFieldSchema): void => {
    if (!field.clears_secrets?.length) return;
    if (stableEqual(readConfigPath(saved, path), readConfigPath(draft, path))) return;
    for (const name of field.clears_secrets) {
      const meta = byName.get(name);
      if (meta?.set) hit.set(name, meta);
    }
  };

  if (schema?.properties) {
    for (const [k, f] of Object.entries(schema.properties)) {
      if (f.type === 'object' && f.properties) {
        for (const [sk, sf] of Object.entries(f.properties)) checkField(`${k}.${sk}`, sf);
      } else {
        checkField(k, f);
      }
    }
  }
  return [...hit.values()];
}

export interface PluginsQueryState {
  view: 'installed' | 'market';
  source: string;
  cat: string;
  q: string;
  action: string;
  /** 只走登录的某一步（凭证 id），空则按缺的顺序全走 */
  track: string;
  drawer: string;
}

export function parsePluginsQuery(sp: URLSearchParams): PluginsQueryState {
  return {
    view: sp.get('view') === 'market' ? 'market' : 'installed',
    source: sp.get('source') ?? 'all',
    cat: sp.get('cat') ?? 'all',
    q: sp.get('q') ?? '',
    action: sp.get('action') ?? '',
    track: sp.get('track') ?? '',
    drawer: sp.get('drawer') ?? '',
  };
}

/** 脱敏本地开发路径，只留末两段，不在界面暴露本机绝对路径 */
export function compactPluginSourceNote(source: PluginIndexItem['source'], marketName?: string): string {
  if (!marketName) return PLUGIN_SOURCE_LABEL[source];
  if (source === 'local') {
    const clean: string = marketName.replace(/\\/gu, '/').replace(/\/+$/u, '');
    const parts: string[] = clean.split('/').filter(Boolean);
    const tail: string = parts.length > 2 ? `…/${parts.slice(-2).join('/')}` : clean;
    return `本地开发（${tail}）`;
  }
  return marketName;
}

export function isValidPageId(id: string | undefined): boolean {
  return Boolean(id && /^[a-z0-9][a-z0-9_-]{0,31}$/u.test(id));
}

/** 找出接管顶层「代答」导航的插件设置页（优先读后端下发的 proxy_redirect，其次查已启用插件清单） */
export function findProxyPluginPage(
  settings: SettingsData | null | undefined,
  pluginsIndex: PluginIndexData | null | undefined,
): { pluginId: string; pageId: string; title: string } | null {
  const redir = settings?.proxy_redirect;
  if (redir && isValidPluginId(redir.plugin_id) && isValidPageId(redir.page_id)) {
    return {
      pluginId: redir.plugin_id,
      pageId: redir.page_id,
      title: redir.title || '代答设置',
    };
  }
  const items: PluginIndexItem[] = pluginsIndex?.items ?? [];
  for (const item of items) {
    if (!item.enabled || !item.settings_pages?.length) continue;
    const hit: PluginSettingsPageEntry | undefined = item.settings_pages.find((p) => p.replaces === 'proxy');
    if (hit && isValidPageId(hit.id)) {
      return { pluginId: item.id, pageId: hit.id, title: hit.title || '代答设置' };
    }
  }
  return null;
}

/** 规范化 4 级模型绑定值（兼容旧字符串 "harness:model" 与新对象 {harness, provider, model, effort}） */
export function normalizeModelBinding(raw: unknown): PluginModelBinding {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>;
    const out: PluginModelBinding = {};
    const h = typeof obj.harness === 'string' ? obj.harness.trim() : '';
    const p = typeof obj.provider === 'string' ? obj.provider.trim() : '';
    const m = typeof obj.model === 'string' ? obj.model.trim() : '';
    const e = typeof obj.effort === 'string' ? obj.effort.trim() : '';
    if (h) out.harness = h;
    if (p) out.provider = p;
    if (m) out.model = m;
    if (e) out.effort = e;
    return out;
  }
  if (typeof raw === 'string' && raw.trim()) {
    const text = raw.trim();
    const idx = text.indexOf(':');
    if (idx > 0) {
      return { harness: text.slice(0, idx).trim(), model: text.slice(idx + 1).trim() };
    }
    return { model: text };
  }
  return {};
}

/** 将 4 级模型绑定格式化为按钮可读摘要 */
export function formatModelBindingLabel(raw: unknown, catalog: readonly ModelCatalogHarness[]): string {
  const binding = normalizeModelBinding(raw);
  if (!binding.harness && !binding.model) return '跟随默认模型';
  const hEntry = catalog.find((h) => h.harness === binding.harness);
  const hLabel = hEntry?.label || binding.harness || '';
  let mLabel = binding.model || '';
  let eLabel = binding.effort || '';
  if (hEntry) {
    for (const prov of hEntry.providers) {
      if (binding.provider && prov.id !== binding.provider) continue;
      const mEntry = prov.models.find((m) => m.id === binding.model);
      if (mEntry) {
        mLabel = mEntry.label || mEntry.id;
        if (binding.effort) {
          const eEntry = mEntry.efforts.find((ef) => ef.value === binding.effort);
          eLabel = eEntry?.label || binding.effort;
        }
        break;
      }
    }
  }
  return [hLabel, mLabel, eLabel].filter(Boolean).join(' · ') || '跟随默认模型';
}
