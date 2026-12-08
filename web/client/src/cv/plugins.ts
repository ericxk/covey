/**
 * 插件中心纯逻辑（零 React/DOM 依赖，单测 web/scripts/plugins.test.mjs）：
 * 状态词与色相、角标聚合、列表排序、市场 5 态、源健康提示、单路径 SVG 二维码与 PNG 导出、
 * 脱敏高亮切分、受限 JSON Schema 表单校验与脏检查、URL 参数编解码。
 */
import type {
  PluginAuthState,
  PluginCatalogItem,
  PluginConfigFieldSchema,
  PluginConfigSchema,
  PluginIndexData,
  PluginIndexItem,
  PluginMarketSourceMeta,
  PluginRunStatus,
  PluginSecretMeta,
  PluginWorkbenchEntry,
  SettingsTab,
} from '@shared/api.interface';
import { PLUGIN_ID_RE } from '@shared/api.interface';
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
  connector: '收件箱与工具',
  declarative: '声明式能力',
  core_hook: '核心钩子',
  environment_adapter: '运行环境适配',
  acp_agent: 'Agent 后端',
  quota_source: '额度数据源',
  workbench: '工作台应用',
};

export const PLUGIN_CATEGORY_LABEL: Readonly<Record<string, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  tool: '工具与技能',
  agent: 'Agent 后端',
};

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
  const total: number = index.items.length;
  const attn: number = pluginsAttentionCount(index);
  if (!total) return '还没有安装';
  return attn > 0 ? `已装 ${total} 个 · ${attn} 个待处理` : `已装 ${total} 个`;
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

/** 提取插件声明的只读收件箱（inbox_source）工作台入口元信息 */
export function inboxEntryOf(item: Pick<PluginIndexItem, 'workbench'> | null | undefined): PluginWorkbenchEntry | null {
  if (!item?.workbench?.length) return null;
  return item.workbench.find((w: PluginWorkbenchEntry) => w.template === 'inbox_source') ?? null;
}

/** 列出全部已启用且提供只读收件箱（inbox_source / has_inbox）能力的插件来源 */
export function inboxSourcesOf(index: PluginIndexData | null | undefined): PluginIndexItem[] {
  if (!index?.items?.length) return [];
  return index.items.filter(
    (it: PluginIndexItem) =>
      it.enabled
      && it.auth_state !== 'signed_out'
      && (it.has_inbox === true || inboxEntryOf(it) !== null),
  );
}

/** 是否存在已启用且提供只读收件箱入口的插件（默认取首个可用来源） */
export function inboxPluginOf(index: PluginIndexData | null | undefined): PluginIndexItem | null {
  return inboxSourcesOf(index)[0] ?? null;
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
      PLUGIN_CATEGORY_LABEL[it.category] ?? it.category,
      ...it.capabilities.map((c) => PLUGIN_CAP_LABEL[c] ?? c),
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

/** 将 0/1 字符串点阵拼成单条 SVG <path>（自动外包 2 模块白边静区） */
export function qrPathFromRows(rows: readonly string[], quiet = 2): { viewBox: number; d: string } {
  const n: number = rows.length;
  if (!n) return { viewBox: 1, d: '' };
  const parts: string[] = [];
  for (let y = 0; y < n; y += 1) {
    const row: string = rows[y] ?? '';
    let x = 0;
    while (x < row.length) {
      if (row[x] === '1') {
        let run = 1;
        while (x + run < row.length && row[x + run] === '1') run += 1;
        parts.push(`M${x + quiet} ${y + quiet}h${run}v1h-${run}z`);
        x += run;
      } else {
        x += 1;
      }
    }
  }
  return { viewBox: n + quiet * 2, d: parts.join('') };
}

/** 离屏 Canvas 12 倍像素导出清晰 PNG（单手机外出保存相册用） */
export function exportQrPngDataUrl(rows: readonly string[], scale = 12, quiet = 2): string | null {
  if (typeof document === 'undefined' || !rows.length) return null;
  const n: number = rows.length;
  const total: number = (n + quiet * 2) * scale;
  const canvas: HTMLCanvasElement = document.createElement('canvas');
  canvas.width = total;
  canvas.height = total;
  const ctx: CanvasRenderingContext2D | null = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.fillStyle = '#FFFFFF';
  ctx.fillRect(0, 0, total, total);
  ctx.fillStyle = '#111111';
  for (let y = 0; y < n; y += 1) {
    const row: string = rows[y] ?? '';
    for (let x = 0; x < row.length; x += 1) {
      if (row[x] === '1') {
        ctx.fillRect((x + quiet) * scale, (y + quiet) * scale, scale, scale);
      }
    }
  }
  return canvas.toDataURL('image/png');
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
  const empty: boolean = val === undefined || val === null || val === '' || (Array.isArray(val) && val.length === 0);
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
    if (field.type === 'object' && field.properties) {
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
  drawer: string;
}

export function parsePluginsQuery(sp: URLSearchParams): PluginsQueryState {
  return {
    view: sp.get('view') === 'market' ? 'market' : 'installed',
    source: sp.get('source') ?? 'all',
    cat: sp.get('cat') ?? 'all',
    q: sp.get('q') ?? '',
    action: sp.get('action') ?? '',
    drawer: sp.get('drawer') ?? '',
  };
}

/** 构造发往管家 / 新话题草稿框的只读收件箱引用文本（只预填，绝不自动发送） */
export function formatInboxQuote(
  item: { chat_name: string; sender: string; snippet: string; open_url?: string },
  sourceName?: string,
): string {
  const cleanSource: string = String(sourceName ?? '').trim();
  const label: string = cleanSource ? `${cleanSource} · ${item.chat_name}` : `消息线索 · ${item.chat_name}`;
  const head = `【${label}】${item.sender}：`;
  const lines: string[] = [head, item.snippet.trim()];
  const link: string | null = safeHttpsUrl(item.open_url);
  if (link) lines.push(`原会话：${link}`);
  lines.push('', '请帮我跟进这件事：');
  return lines.join('\n');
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
