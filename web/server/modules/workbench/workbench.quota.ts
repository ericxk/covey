/* 数据约定 v42 / v109：账号与额度。Covey 推来的 settings 条目 quota（jsonb）理成页面要的形状，形状不对的字段当没有；
 * 发件 quota_refresh 与 quota_account 的 payload 校验。纯函数，单测在 scripts/quota.test.mjs。 */
import {
  QUOTA_ACTIONS, QUOTA_KINDS, QUOTA_MODES, QUOTA_STATES, QUOTA_STATUSES, QUOTA_SWITCH_RULES,
  type QuotaAccount, type QuotaAccountPayload, type QuotaAction, type QuotaData, type QuotaKind,
  type QuotaManual, type QuotaMode, type QuotaPool, type QuotaRefresh, type QuotaSource, type QuotaState,
  type QuotaStatus, type QuotaSwitch, type QuotaSwitchRule, type QuotaWindow,
} from '@shared/api.interface';
import { count, cut, isObj, obj, seconds, str } from './workbench.util';

const stateOf = (v: unknown): QuotaState => ((QUOTA_STATES as readonly string[]).includes(str(v)) ? (str(v) as QuotaState) : 'unknown');
const when = (v: unknown): number | null => (seconds(v) > 0 ? seconds(v) : null);
const nonNegInt = (v: unknown): number | undefined =>
  typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : undefined;

const SOURCE_ID_RE = /^[a-z0-9][a-z0-9._-]{0,40}$/u;
const GROUP_KEY_RE = /^[a-z0-9][a-z0-9_-]{0,20}$/u;
const ACCOUNT_OP_KEYS = new Set(['source', 'action', 'name', 'groups', 'move']);
const MAX_ACTION_GROUPS = 8;

/** 一个来源最多几个号、一个号最多几个池、一个池最多几个窗口、最多几个来源 */
export const QUOTA_MAX = { sources: 20, accounts: 50, pools: 4, windows: 8 } as const;

function windowOf(v: unknown): QuotaWindow | null {
  if (!isObj(v)) return null;
  const w: Record<string, unknown> = obj(v);
  const kind: string = str(w.kind);
  const left: unknown = w.left;
  const out: QuotaWindow = {
    kind: kind === '5h' || kind === '7d' || kind === 'day' ? kind : 'other',
    label: cut(w.label, 12),
    // 读不到是 null，不是 0；超出 0~1 的收回来
    left: typeof left === 'number' && Number.isFinite(left) ? Math.min(1, Math.max(0, left)) : null,
  };
  if (seconds(w.resets_at)) out.resets_at = seconds(w.resets_at);
  if (seconds(w.checked_at)) out.checked_at = seconds(w.checked_at);
  if (typeof w.ceiling === 'number' && Number.isFinite(w.ceiling)) out.ceiling = Math.min(1, Math.max(0, w.ceiling));
  return out;
}

function poolOf(v: unknown): QuotaPool | null {
  if (!isObj(v)) return null;
  const p: Record<string, unknown> = obj(v);
  const windows: QuotaWindow[] = (Array.isArray(p.windows) ? p.windows : [])
    .map(windowOf)
    .filter((w: QuotaWindow | null): w is QuotaWindow => w !== null)
    .slice(0, QUOTA_MAX.windows);
  const topics: number | undefined = nonNegInt(p.topics);
  return {
    key: cut(p.key, 20),
    label: cut(p.label, 20),
    active: p.active === true,
    ...(p.pinned === true ? { pinned: true } : {}),
    ...(topics !== undefined ? { topics } : {}),
    state: stateOf(p.state),
    available_at: when(p.available_at),
    windows,
  };
}

const EMAIL = /^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/u;

function accountOf(v: unknown): QuotaAccount | null {
  if (!isObj(v)) return null;
  const a: Record<string, unknown> = obj(v);
  const name: string = cut(a.name, 20);
  if (!name) return null;
  const pools: QuotaPool[] = (Array.isArray(a.pools) ? a.pools : [])
    .map(poolOf)
    .filter((p: QuotaPool | null): p is QuotaPool => p !== null)
    .slice(0, QUOTA_MAX.pools);
  const login: string = str(a.login);
  const topics: number | undefined = nonNegInt(a.topics);
  const probedAt: number = seconds(a.probed_at);
  return {
    name,
    ...(login.length <= 80 && EMAIL.test(login) ? { login } : {}),
    state: stateOf(a.state),
    available_at: when(a.available_at),
    ...(a.pinned === true ? { pinned: true } : {}),
    ...(topics !== undefined ? { topics } : {}),
    ...(probedAt > 0 ? { probed_at: probedAt } : {}),
    pools,
  };
}

function manualMapOf(v: unknown): Record<string, QuotaManual> | undefined {
  if (!isObj(v)) return undefined;
  const out: Record<string, QuotaManual> = {};
  for (const [k, raw] of Object.entries(obj(v)).slice(0, MAX_ACTION_GROUPS)) {
    if (!GROUP_KEY_RE.test(k) || !isObj(raw)) continue;
    const m: Record<string, unknown> = obj(raw);
    const to: string = cut(m.to, 20);
    if (!to) continue;
    out[k] = { to, at: seconds(m.at), move: m.move === true };
  }
  return Object.keys(out).length ? out : undefined;
}

function switchedMapOf(v: unknown): Record<string, QuotaSwitch> | undefined {
  if (!isObj(v)) return undefined;
  const out: Record<string, QuotaSwitch> = {};
  for (const [k, raw] of Object.entries(obj(v)).slice(0, MAX_ACTION_GROUPS)) {
    if (!GROUP_KEY_RE.test(k) || !isObj(raw)) continue;
    const sw: Record<string, unknown> = obj(raw);
    const atVal: number = seconds(sw.at);
    if (atVal <= 0) continue;
    out[k] = { at: atVal, from: cut(sw.from, 20), to: cut(sw.to, 20), why: cut(sw.why, 80) };
  }
  return Object.keys(out).length ? out : undefined;
}

function actionsOf(v: unknown): QuotaAction[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: QuotaAction[] = [];
  for (const item of v) {
    if (typeof item === 'string' && (QUOTA_ACTIONS as readonly string[]).includes(item) && !out.includes(item as QuotaAction)) {
      out.push(item as QuotaAction);
    }
  }
  return out;
}

function sourceOf(v: unknown): QuotaSource | null {
  if (!isObj(v)) return null;
  const s: Record<string, unknown> = obj(v);
  const id: string = cut(s.id, 60);
  if (!id) return null;
  const accounts: QuotaAccount[] = (Array.isArray(s.accounts) ? s.accounts : [])
    .map(accountOf)
    .filter((a: QuotaAccount | null): a is QuotaAccount => a !== null)
    .slice(0, QUOTA_MAX.accounts);
  const kind: string = str(s.kind);
  const link: string = str(s.link);
  const modeStr: string = str(s.mode);
  const mode: QuotaMode | undefined = (QUOTA_MODES as readonly string[]).includes(modeStr) ? (modeStr as QuotaMode) : undefined;
  const actions: QuotaAction[] | undefined = actionsOf(s.actions);
  const only: string = cut(s.only, 20);
  const manual: Record<string, QuotaManual> | undefined = manualMapOf(s.manual);
  const switched: Record<string, QuotaSwitch> | undefined = switchedMapOf(s.switched);
  const ruleStr: string = str(s.switch_rule);
  const switchRule: QuotaSwitchRule | undefined = (QUOTA_SWITCH_RULES as readonly string[]).includes(ruleStr)
    ? (ruleStr as QuotaSwitchRule)
    : undefined;
  return {
    id,
    kind: ((QUOTA_KINDS as readonly string[]).includes(kind) ? kind : 'command') as QuotaKind,
    title: cut(s.title, 20) || id,
    // 只留 https 链接
    ...(/^https:\/\/\S{1,290}$/u.test(link) ? { link } : {}),
    collected_at: seconds(s.collected_at),
    ttl: Math.max(30, seconds(s.ttl) || 600),
    stale_after: Math.max(30, seconds(s.stale_after) || 600),
    read_at: seconds(s.read_at),
    failing: s.failing === true,
    why: s.failing === true ? cut(s.why, 60) : '',
    // v84：旧 Covey 不推 status 时按 failing 补；warning 同 Covey 的上限 160 字
    status: (QUOTA_STATUSES as readonly string[]).includes(str(s.status)) ? (str(s.status) as QuotaStatus) : s.failing === true ? 'error' : 'ok',
    warning: cut(s.warning, 160),
    stale: s.stale === true,
    usable: count(s.usable),
    total: count(s.total),
    next_available_at: when(s.next_available_at),
    low: s.low === true,
    dry: s.dry === true,
    expand: s.expand === true,
    pooled: s.pooled !== false,
    // v62：Harness 自己的账号池；旧 Covey 不推时不带，页面按 kind 认（quota.ts rotatesOf）
    ...(typeof s.rotates === 'boolean' ? { rotates: s.rotates } : {}),
    // v109：账号池控制模式、支持的操作、手动指定与最近换号（只加不改；旧 Covey 或只读来源不带）
    ...(mode ? { mode } : {}),
    ...(actions !== undefined ? { actions } : {}),
    ...(mode === 'locked' && only ? { only } : {}),
    ...(manual ? { manual } : {}),
    ...(switched ? { switched } : {}),
    ...(switchRule ? { switch_rule: switchRule } : {}),
    relogin: (Array.isArray(s.relogin) ? s.relogin : []).filter((x: unknown) => typeof x === 'string').slice(0, QUOTA_MAX.accounts).map((x: string) => x.slice(0, 80)),
    accounts,
  };
}

function refreshOf(v: unknown): QuotaRefresh {
  const r: Record<string, unknown> = obj(v);
  return { at: seconds(r.at), busy: r.busy === true, cooldown: seconds(r.cooldown) || 300 };
}

/** settings 条目 quota 的 data → 页面要的形状；不是对象就是 undefined（页面不画「账号与额度」）；sources 是空的也照给，页面据此收起这一页 */
export function quotaOf(v: unknown): QuotaData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const sources: QuotaSource[] = (Array.isArray(d.sources) ? d.sources : [])
    .map(sourceOf)
    .filter((s: QuotaSource | null): s is QuotaSource => s !== null)
    .slice(0, QUOTA_MAX.sources);
  const relogin = (Array.isArray(d.relogin) ? d.relogin : [])
    .filter(isObj)
    .map((r: unknown) => ({ source: cut(obj(r).source, 20), name: cut(obj(r).name, 80) }))
    .filter((r: { source: string; name: string }) => r.name !== '')
    .slice(0, QUOTA_MAX.accounts);
  return { at: seconds(d.at), read_at: seconds(d.read_at), relogin, sources, refresh: refreshOf(d.refresh) };
}

/** v42：发件 quota_refresh：不带 topic_key、project_key，payload 是空的 */
export function quotaRefreshShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { ok: true } | { error: string } {
  if (topicKey || projectKey) return { error: 'quota_refresh 不带 topic_key、project_key' };
  if (Object.keys(payload).length > 0) return { error: 'quota_refresh 的 payload 是空的' };
  return { ok: true };
}

/** v109：发件 quota_account：不带 topic_key、project_key，payload 为 {source, action, name?, groups?, move?} */
export function quotaAccountShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { ok: true; payload: QuotaAccountPayload } | { error: string } {
  if (topicKey || projectKey) return { error: 'quota_account 不带 topic_key、project_key' };
  for (const key of Object.keys(payload)) {
    if (!ACCOUNT_OP_KEYS.has(key)) return { error: `quota_account 不认识 ${key.slice(0, 20)}` };
  }
  const source: unknown = payload.source;
  if (typeof source !== 'string' || !SOURCE_ID_RE.test(source)) {
    return { error: 'quota_account 的 source 不合法' };
  }
  const action: unknown = payload.action;
  if (typeof action !== 'string' || !(QUOTA_ACTIONS as readonly string[]).includes(action)) {
    return { error: `quota_account 的 action 只能是 ${QUOTA_ACTIONS.join('、')} 之一` };
  }
  const clean: QuotaAccountPayload = { source, action: action as QuotaAction };
  if (action === 'auto') {
    if (payload.name !== undefined && payload.name !== '') {
      return { error: '回到自动（auto）不需要传账号名' };
    }
  } else {
    if (typeof payload.name !== 'string') return { error: '账号名要是 1 到 20 字的文字' };
    const trimmed: string = payload.name.trim();
    if (!trimmed || Array.from(trimmed).length > 20) return { error: '账号名要是 1 到 20 字的文字' };
    clean.name = trimmed;
  }
  if (action === 'use') {
    if (payload.groups !== undefined) {
      if (!Array.isArray(payload.groups) || payload.groups.length === 0 || payload.groups.length > MAX_ACTION_GROUPS) {
        return { error: `groups 要是 1 到 ${MAX_ACTION_GROUPS} 个模型组的列表` };
      }
      const deduped: string[] = [];
      for (const item of payload.groups) {
        if (typeof item !== 'string' || !GROUP_KEY_RE.test(item)) {
          return { error: `模型组名不合法：${String(item).slice(0, 20)}` };
        }
        if (!deduped.includes(item)) deduped.push(item);
      }
      clean.groups = deduped;
    }
    if (payload.move !== undefined) {
      if (typeof payload.move !== 'boolean') return { error: 'move 要是布尔值' };
      clean.move = payload.move;
    }
  } else {
    if (payload.groups !== undefined) return { error: `${action} 操作不需要传 groups` };
    if (payload.move !== undefined) return { error: `${action} 操作不需要传 move` };
  }
  return { ok: true, payload: clean };
}
