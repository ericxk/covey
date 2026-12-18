/**
 * 插件面板槽（数据约定 v110）纯模型：深链解析与回写、面板选择与未读判定、
 * 只读直调工具白名单预检、发件（say + panel_origin / plugin_op panel_call）请求构造与载荷校验。
 * 零 React / DOM 依赖，供宿主组件与 Node 单测直接导入。
 */
import {
  PANEL_ACTION_RE,
  PANEL_BUNDLE_MAX_BYTES,
  PANEL_CALL_ARGS_MAX_BYTES,
  PANEL_ID_RE,
  PANEL_REFS_MAX,
  PANEL_STRUCTURED_MAX_BYTES,
  PANEL_TOOL_RE,
  PLUGIN_ID_RE,
  type OutboxRequest,
  type PanelRefSummary,
  type PanelSnapshotResponse,
  type SayPanelOrigin,
  type SnapshotTopic,
} from '@shared/api.interface';

const MAX_JSON_DEPTH = 32;
const TITLE_MAX_CHARS = 64;
const PROPOSAL_ID_RE = /^[A-Za-z0-9_-]{1,64}$/u;
const HIGH_RISK_ACTION_RE = /(?:^|[._-])(?:stop|kill|delete|remove|drop|reset|force|push|merge|deploy|publish|restart|terminate)(?:$|[._-])/iu;

export interface PanelKeyRef {
  pluginId: string;
  panelId: string;
}

export interface PanelDeepLink extends PanelKeyRef {
  turnKey?: string;
}

export function formatPanelKey(pluginId: string, panelId: string): string {
  return `${pluginId}:${panelId}`;
}

export function parsePanelKeyString(raw: string | null | undefined): PanelKeyRef | null {
  if (typeof raw !== 'string') return null;
  const trimmed: string = raw.trim();
  const sep: number = trimmed.indexOf(':');
  if (sep <= 0 || sep !== trimmed.lastIndexOf(':')) return null;
  const pluginId: string = trimmed.slice(0, sep);
  const panelId: string = trimmed.slice(sep + 1);
  if (!PLUGIN_ID_RE.test(pluginId) || !PANEL_ID_RE.test(panelId)) return null;
  return { pluginId, panelId };
}

/** 解析话题页深链 `?panel=<pluginId>:<panelId>` 及可选 `&turn=<turnKey>` */
export function parsePanelDeepLink(search: string): PanelDeepLink | null {
  if (!search) return null;
  const qs = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
  const parsed: PanelKeyRef | null = parsePanelKeyString(qs.get('panel'));
  if (!parsed) return null;
  const rawTurn: string = (qs.get('turn') ?? '').trim();
  if (rawTurn && rawTurn.length <= 128 && !rawTurn.includes('\0')) {
    return { ...parsed, turnKey: rawTurn };
  }
  return parsed;
}

/** 在不破坏其余查询参数的前提下写入或移除 `panel` 深链参数（换面板时可按需清掉旧的 `turn` 过滤） */
export function withPanelSearch(
  search: string,
  panel: PanelKeyRef | null,
  opts: { clearTurn?: boolean } = {},
): string {
  const qs = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
  if (panel && PLUGIN_ID_RE.test(panel.pluginId) && PANEL_ID_RE.test(panel.panelId)) {
    qs.set('panel', formatPanelKey(panel.pluginId, panel.panelId));
  } else {
    qs.delete('panel');
  }
  if (opts.clearTurn) qs.delete('turn');
  const out: string = qs.toString();
  // 还原 panel 参数里的明文冒号，与后端 web_links.panel_url 口径一致
  return out ? `?${out.replace(/(^|&)panel=([^&]*)/u, (_m, p1: string, p2: string) => `${p1}panel=${p2.replace(/%3A/giu, ':')}`)}` : '';
}

/** 清除查询串里的 `turn` 过滤参数并保留 `?panel=` 明文冒号与其他参数 */
export function withoutTurnSearch(search: string): string {
  const qs = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
  qs.delete('turn');
  const out: string = qs.toString();
  return out ? `?${out.replace(/(^|&)panel=([^&]*)/u, (_m, p1: string, p2: string) => `${p1}panel=${p2.replace(/%3A/giu, ':')}`)}` : '';
}

export function resolveTopicPanels(topic: Pick<SnapshotTopic, 'panel_refs'> | undefined): readonly PanelRefSummary[] {
  const raw = topic?.panel_refs;
  if (!Array.isArray(raw) || raw.length === 0) return [];
  return raw
    .filter(
      (item: PanelRefSummary) =>
        Boolean(item) && PLUGIN_ID_RE.test(item.plugin_id) && PANEL_ID_RE.test(item.panel_id),
    )
    .slice(0, PANEL_REFS_MAX);
}

/** 按优先级选出话题当前展示的面板：深链（未绑定时返回 null 以提示解绑） > 本话题记忆选中 > 最近活跃首项 */
export function pickActivePanel(
  refs: readonly PanelRefSummary[],
  preferred?: PanelKeyRef | null,
  deepLink?: PanelKeyRef | null,
): PanelRefSummary | null {
  if (refs.length === 0) return null;
  if (deepLink) {
    return refs.find((r) => r.plugin_id === deepLink.pluginId && r.panel_id === deepLink.panelId) ?? null;
  }
  if (preferred) {
    const hit = refs.find((r) => r.plugin_id === preferred.pluginId && r.panel_id === preferred.panelId);
    if (hit) return hit;
  }
  return refs[0];
}

export function hasUnreadPanel(
  refs: readonly PanelRefSummary[],
  topicKey: string,
  seenSeqByPanel: Readonly<Record<string, number>>,
): boolean {
  if (!topicKey || refs.length === 0) return false;
  for (const r of refs) {
    const seen: number = seenSeqByPanel[`${topicKey}:${r.plugin_id}:${r.panel_id}`] ?? 0;
    if (r.attention && r.last_seq > seen) return true;
    if (r.last_seq > 0 && r.last_seq > seen) return true;
  }
  return false;
}

export function utf8ByteLength(text: string): number {
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
  return text.length * 3;
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

export function hasNulOrExcessDepth(v: unknown, depth = 0): boolean {
  if (depth > MAX_JSON_DEPTH) return true;
  if (typeof v === 'string') return v.includes('\0');
  if (typeof v === 'number') return !Number.isFinite(v);
  if (!v || typeof v !== 'object') return false;
  if (Array.isArray(v)) return v.some((x: unknown) => hasNulOrExcessDepth(x, depth + 1));
  for (const [k, val] of Object.entries(v as Record<string, unknown>)) {
    if (k.includes('\0') || hasNulOrExcessDepth(val, depth + 1)) return true;
  }
  return false;
}

function clipChars(v: string, max: number): string {
  const clean: string = v.replace(/\0/gu, '').trim();
  const arr: string[] = Array.from(clean);
  return arr.length <= max ? clean : `${arr.slice(0, Math.max(1, max - 1)).join('')}…`;
}

/**
 * 面板只读直调预检（对齐 v110 约定）：
 * - mcp 后端会在 panel_refs[].read_tools 声明白名单，宿主在发出前先按白名单拦掉未授权工具；
 * - plugin_rpc 后端不在清单枚举工具，故意省略 read_tools（undefined），宿主只检 PANEL_TOOL_RE 并透传由后端核验 read_only。
 */
export function canCallPanelReadTool(
  ref: Pick<PanelRefSummary, 'read_tools'>,
  tool: string,
): { ok: true } | { ok: false; reason: string } {
  if (typeof tool !== 'string' || !PANEL_TOOL_RE.test(tool)) {
    return { ok: false, reason: '工具名格式不符合面板只读调用规范' };
  }
  if (ref.read_tools !== undefined && !ref.read_tools.includes(tool)) {
    return { ok: false, reason: `工具「${tool}」不在当前面板的只读白名单内` };
  }
  return { ok: true };
}

export function validatePanelCallArgs(
  raw: unknown,
): { ok: true; args: Record<string, unknown> } | { ok: false; reason: string } {
  if (raw === undefined || raw === null) return { ok: true, args: {} };
  if (!isPlainObject(raw)) return { ok: false, reason: '只读工具参数必须是 JSON 对象' };
  if (hasNulOrExcessDepth(raw)) return { ok: false, reason: '只读工具参数包含非法字符、非有限数或嵌套过深' };
  let encoded: string;
  try {
    encoded = JSON.stringify(raw);
  } catch {
    return { ok: false, reason: '只读工具参数无法序列化为 JSON' };
  }
  if (utf8ByteLength(encoded) > PANEL_CALL_ARGS_MAX_BYTES) {
    return { ok: false, reason: `只读工具参数超过 ${Math.round(PANEL_CALL_ARGS_MAX_BYTES / 1024)} KiB 上限` };
  }
  return { ok: true, args: raw };
}

export function validatePanelStructured(
  raw: unknown,
): { ok: true; value?: Record<string, unknown> } | { ok: false; reason: string } {
  if (raw === undefined || raw === null) return { ok: true };
  if (!isPlainObject(raw)) return { ok: false, reason: '附带结构化参数必须是 JSON 对象' };
  if (hasNulOrExcessDepth(raw)) return { ok: false, reason: '附带结构化参数包含非法字符或嵌套过深' };
  let encoded: string;
  try {
    encoded = JSON.stringify(raw);
  } catch {
    return { ok: false, reason: '附带结构化参数无法序列化为 JSON' };
  }
  if (utf8ByteLength(encoded) > PANEL_STRUCTURED_MAX_BYTES) {
    return { ok: false, reason: `附带结构化参数超过 ${Math.round(PANEL_STRUCTURED_MAX_BYTES / 1024)} KiB 上限` };
  }
  return { ok: true, value: raw };
}

export function isHighRiskProposal(proposal: { action: string; highRisk?: boolean }): boolean {
  return Boolean(proposal.highRisk) || HIGH_RISK_ACTION_RE.test(proposal.action || '');
}

/** 构造经宿主确认后的发回话题请求（kind='say' + panel_origin，绝不夹带 PANEL_SAY_EXCLUSIVE 字段） */
export function buildPanelSayRequest(opts: {
  opId: string;
  topicKey: string;
  text: string;
  delivery?: 'steer' | 'queue';
  pluginId: string;
  panelId: string;
  panelTitle?: string;
  action: string;
  proposalId?: string;
  turnKey?: string;
  structured?: Record<string, unknown>;
}): { ok: true; request: OutboxRequest } | { ok: false; reason: string } {
  const text: string = opts.text.replace(/\0/gu, '').trim();
  if (!text) return { ok: false, reason: '发送正文不能为空' };
  if (!opts.topicKey) return { ok: false, reason: '缺少目标话题' };
  if (!PLUGIN_ID_RE.test(opts.pluginId) || !PANEL_ID_RE.test(opts.panelId)) {
    return { ok: false, reason: '面板标识不合法' };
  }
  const action: string = PANEL_ACTION_RE.test(opts.action) ? opts.action : 'panel_action';
  const structCheck = validatePanelStructured(opts.structured);
  if (!structCheck.ok) return { ok: false, reason: 'reason' in structCheck ? structCheck.reason : '结构化数据校验未通过' };
  const origin: SayPanelOrigin = {
    plugin_id: opts.pluginId,
    panel_id: opts.panelId,
    action,
    ...(opts.panelTitle ? { panel_title: clipChars(opts.panelTitle, TITLE_MAX_CHARS) } : {}),
    ...(opts.proposalId && PROPOSAL_ID_RE.test(opts.proposalId) ? { proposal_id: opts.proposalId } : {}),
    ...(opts.turnKey && opts.turnKey.length <= 128 && !opts.turnKey.includes('\0') ? { turn_key: opts.turnKey } : {}),
    ...(structCheck.value ? { structured: structCheck.value } : {}),
  };
  return {
    ok: true,
    request: {
      op_id: opts.opId,
      kind: 'say',
      topic_key: opts.topicKey,
      payload: {
        text,
        ...(opts.delivery ? { delivery: opts.delivery } : {}),
        panel_origin: origin,
      },
    },
  };
}

/** 构造面板只读工具直调请求（topic_key 仅放发件外层，严禁写进 payload） */
export function buildPanelCallRequest(opts: {
  opId: string;
  topicKey: string;
  pluginId: string;
  panelId: string;
  tool: string;
  args?: Record<string, unknown>;
}): { ok: true; request: OutboxRequest } | { ok: false; reason: string } {
  if (!opts.topicKey) return { ok: false, reason: '缺少目标话题' };
  if (!PLUGIN_ID_RE.test(opts.pluginId) || !PANEL_ID_RE.test(opts.panelId)) {
    return { ok: false, reason: '面板标识不合法' };
  }
  if (!PANEL_TOOL_RE.test(opts.tool)) return { ok: false, reason: '工具名格式不合法' };
  const argsCheck = validatePanelCallArgs(opts.args);
  if (!argsCheck.ok) return { ok: false, reason: 'reason' in argsCheck ? argsCheck.reason : '工具参数校验未通过' };
  return {
    ok: true,
    request: {
      op_id: opts.opId,
      kind: 'plugin_op',
      topic_key: opts.topicKey,
      payload: {
        action: 'panel_call',
        plugin_id: opts.pluginId,
        panel_id: opts.panelId,
        tool: opts.tool,
        args: argsCheck.args,
      },
    },
  };
}

/** 校验单包大小与 SHA-256（浏览器安全上下文支持 WebCrypto 时核对摘要，非安全上下文至少核对字节长度与上限） */
export async function verifyPanelBundleIntegrity(
  html: string,
  expectedBytes: number,
  expectedSha256: string,
): Promise<{ ok: true } | { ok: false; reason: string }> {
  if (!html || html.includes('\0')) return { ok: false, reason: '面板单包内容为空或含非法空字符' };
  const bytes: number = utf8ByteLength(html);
  if (bytes > PANEL_BUNDLE_MAX_BYTES) {
    return { ok: false, reason: `面板单包体积超过 ${Math.round(PANEL_BUNDLE_MAX_BYTES / 1024)} KiB 上限` };
  }
  if (expectedBytes > 0 && bytes !== expectedBytes) {
    return { ok: false, reason: '面板单包字节数与声明不一致' };
  }
  if (expectedSha256 && !/^[0-9a-f]{64}$/u.test(expectedSha256)) {
    return { ok: false, reason: '面板单包摘要格式异常' };
  }
  const subtle = typeof globalThis !== 'undefined' ? globalThis.crypto?.subtle : undefined;
  if (subtle && expectedSha256 && typeof TextEncoder !== 'undefined') {
    const digest = await subtle.digest('SHA-256', new TextEncoder().encode(html));
    const actual: string = Array.from(new Uint8Array(digest), (b: number) => b.toString(16).padStart(2, '0')).join('');
    if (actual !== expectedSha256) {
      return { ok: false, reason: '面板单包 SHA-256 校验未通过，已阻止装载' };
    }
  }
  return { ok: true };
}

export function panelBackendNotice(status: PanelSnapshotResponse['backend_status'] | undefined): string {
  switch (status) {
    case 'stopped':
      return '插件后端当前未运行，以下展示最近持久化快照；只读刷新与实时更新将在插件启动后恢复。';
    case 'needs_setup':
      return '插件尚未完成初始化配置，以下展示最近快照；请前往插件中心补齐配置。';
    case 'error_paused':
      return '插件后端因异常已熔断暂停，以下展示最近快照；可在插件中心排查日志并重启。';
    case 'disabled':
      return '所属插件已停用，以下仅保留最后快照供查阅。';
    default:
      return '';
  }
}
