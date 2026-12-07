/**
 * 插件中心发件形状校验、敏感载荷擦除与回执整形（数据约定 v80）。
 * 纯函数不碰库、不带 Nest 装饰器，供服务端与 node:test 单测共用。
 */
import {
  PLUGIN_HEAVY_READ_ACTIONS,
  PLUGIN_ID_RE,
  PLUGIN_OP_ACTIONS,
  PLUGIN_READ_ACTIONS,
  PLUGIN_SENSITIVE_DATA_ACTIONS,
  type PluginOpAction,
  type PluginOpPayload,
  type PluginOpResultData,
} from '@shared/api.interface';
import { isObj, str } from './workbench.util';

const SECRET_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/u;
const TRACK_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;
const MARKET_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;
const SESSION_ID_RE = /^[A-Za-z0-9_.:-]{1,96}$/u;
const DIGEST_RE = /^[A-Za-z0-9_.:-]{8,128}$/u;
const VERSION_RE = /^[A-Za-z0-9._+-]{1,64}$/u;
const PIN_RE = /^\d{4,12}$/u;

export const PLUGIN_SECRET_MAX_BYTES = 16 * 1024;
export const PLUGIN_CONFIG_MAX_BYTES = 64 * 1024;
export const PLUGIN_SENSITIVE_DATA_TTL_MS = 60 * 1000;
const PLUGIN_FIELDS_MAX = 16;
const PLUGIN_FIELD_VAL_MAX = 1024;

export const isPluginOpAction = (v: unknown): v is PluginOpAction =>
  typeof v === 'string' && (PLUGIN_OP_ACTIONS as readonly string[]).includes(v);

export const isPluginReadAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_READ_ACTIONS as readonly string[]).includes(v);

export const isPluginHeavyReadAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_HEAVY_READ_ACTIONS as readonly string[]).includes(v);

export const isPluginSensitiveDataAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_SENSITIVE_DATA_ACTIONS as readonly string[]).includes(v);

const checkAllowedKeys = (payload: Record<string, unknown>, allowed: readonly string[], action: string): string | null => {
  const extra: string | undefined = Object.keys(payload).find((k: string) => !allowed.includes(k));
  return extra ? `plugin_op(${action}) 不认识 ${extra}` : null;
};

const reqPluginId = (payload: Record<string, unknown>, action: string): string | { error: string } => {
  const id: string = str(payload.plugin_id).trim();
  if (!PLUGIN_ID_RE.test(id)) return { error: `plugin_op(${action}) 的 plugin_id 不合法` };
  return id;
};

const isErr = (v: unknown): v is { error: string } => typeof v === 'object' && v !== null;

const optId = (v: unknown, re: RegExp, label: string): string | undefined | { error: string } => {
  if (v === undefined || v === '') return undefined;
  if (typeof v !== 'string' || !re.test(v.trim())) return { error: `${label} 不合法` };
  return v.trim();
};

/** 校验并规整 plugin_op 发件 payload：禁止绑定话题/专项，严守各动作字段白名单与体量上限 */
export function pluginOpShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): PluginOpPayload | { error: string } {
  if (topicKey || projectKey) return { error: 'plugin_op 不带 topic_key 和 project_key' };
  const rawAction: string = str(payload.action).trim();
  if (!isPluginOpAction(rawAction)) return { error: 'plugin_op 的 action 不合法' };
  const action: PluginOpAction = rawAction;

  switch (action) {
    case 'catalog_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'source', 'cat', 'q', 'market_id'], action);
      if (bad) return { error: bad };
      const out: PluginOpPayload = { action };
      if (payload.source !== undefined) {
        if (typeof payload.source !== 'string' || payload.source.length > 32) return { error: 'source 不合法' };
        if (payload.source.trim()) out.source = payload.source.trim();
      }
      if (payload.cat !== undefined) {
        if (typeof payload.cat !== 'string' || payload.cat.length > 32) return { error: 'cat 不合法' };
        if (payload.cat.trim()) out.cat = payload.cat.trim();
      }
      if (payload.q !== undefined) {
        if (typeof payload.q !== 'string' || Array.from(payload.q).length > 120) return { error: 'q 最多 120 字' };
        if (payload.q.trim()) out.q = payload.q.trim();
      }
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      if (mid) out.market_id = mid;
      return out;
    }

    case 'logs_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'since_seq', 'limit', 'src', 'q'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const out: PluginOpPayload = { action, plugin_id: id };
      if (payload.since_seq !== undefined) {
        if (typeof payload.since_seq !== 'number' || !Number.isInteger(payload.since_seq) || payload.since_seq < 0) {
          return { error: 'since_seq 要是非负整数' };
        }
        out.since_seq = payload.since_seq;
      }
      if (payload.limit !== undefined) {
        if (typeof payload.limit !== 'number' || !Number.isInteger(payload.limit) || payload.limit < 1 || payload.limit > 500) {
          return { error: 'limit 要在 1 到 500 之间' };
        }
        out.limit = payload.limit;
      }
      if (payload.src !== undefined) {
        if (payload.src !== 'all' && payload.src !== 'program' && payload.src !== 'hub') {
          return { error: 'src 只能是 all、program 或 hub' };
        }
        out.src = payload.src;
      }
      if (payload.q !== undefined) {
        if (typeof payload.q !== 'string' || Array.from(payload.q).length > 120) return { error: 'q 最多 120 字' };
        if (payload.q.trim()) out.q = payload.q.trim();
      }
      return out;
    }

    case 'inbox_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'limit'], action);
      if (bad) return { error: bad };
      const out: PluginOpPayload = { action };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      if (pid) out.plugin_id = pid;
      if (payload.limit !== undefined) {
        if (typeof payload.limit !== 'number' || !Number.isInteger(payload.limit) || payload.limit < 1 || payload.limit > 50) {
          return { error: 'limit 要在 1 到 50 之间' };
        }
        out.limit = payload.limit;
      }
      return out;
    }

    case 'preview': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'market_id', 'version'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const out: PluginOpPayload = { action, plugin_id: id };
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      if (mid) out.market_id = mid;
      const ver = optId(payload.version, VERSION_RE, 'version');
      if (isErr(ver)) return ver;
      if (ver) out.version = ver;
      return out;
    }

    case 'preview_cancel':
    case 'preview_status': {
      const bad = checkAllowedKeys(payload, ['action', 'preview_id', 'plugin_id'], action);
      if (bad) return { error: bad };
      const prevId: string = str(payload.preview_id).trim();
      if (!SESSION_ID_RE.test(prevId)) return { error: `plugin_op(${action}) 要合法的 preview_id` };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      return { action, preview_id: prevId, ...(pid ? { plugin_id: pid } : {}) };
    }

    case 'install':
    case 'upgrade': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'preview_id', 'permissions_digest', 'accept_unofficial_risk'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const prevId: string = str(payload.preview_id).trim();
      if (!SESSION_ID_RE.test(prevId)) return { error: `plugin_op(${action}) 要合法的 preview_id` };
      const digest: string = str(payload.permissions_digest).trim();
      if (!DIGEST_RE.test(digest)) return { error: `plugin_op(${action}) 要合法的 permissions_digest` };
      const acceptRisk: boolean | undefined = typeof payload.accept_unofficial_risk === 'boolean'
        ? payload.accept_unofficial_risk
        : undefined;
      if (payload.accept_unofficial_risk !== undefined && acceptRisk === undefined) {
        return { error: 'accept_unofficial_risk 要是布尔' };
      }
      return {
        action,
        plugin_id: id,
        preview_id: prevId,
        permissions_digest: digest,
        ...(acceptRisk !== undefined ? { accept_unofficial_risk: acceptRisk } : {}),
      };
    }

    case 'rollback': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'version'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const ver = optId(payload.version, VERSION_RE, 'version');
      if (isErr(ver)) return ver;
      return { action, plugin_id: id, ...(ver ? { version: ver } : {}) };
    }

    case 'uninstall': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'keep_data'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (payload.keep_data !== undefined && typeof payload.keep_data !== 'boolean') return { error: 'keep_data 要是布尔' };
      return { action, plugin_id: id, keep_data: payload.keep_data !== false };
    }

    case 'toggle': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'enabled'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (typeof payload.enabled !== 'boolean') return { error: 'toggle 的 enabled 要是布尔' };
      return { action, plugin_id: id, enabled: payload.enabled };
    }

    case 'auto_upgrade_set': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'auto_upgrade'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (typeof payload.auto_upgrade !== 'boolean') return { error: 'auto_upgrade 要是布尔' };
      return { action, plugin_id: id, auto_upgrade: payload.auto_upgrade };
    }

    case 'restart': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      return { action, plugin_id: id };
    }

    case 'check_updates': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id'], action);
      if (bad) return { error: bad };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      return { action, ...(pid ? { plugin_id: pid } : {}) };
    }

    case 'market_sync': {
      const bad = checkAllowedKeys(payload, ['action', 'market_id'], action);
      if (bad) return { error: bad };
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      return { action, ...(mid ? { market_id: mid } : {}) };
    }

    case 'config_save': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'config', 'check'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (!isObj(payload.config)) return { error: 'config_save 的 config 要是对象' };
      const cfg: Record<string, unknown> = payload.config as Record<string, unknown>;
      if (Buffer.byteLength(JSON.stringify(cfg), 'utf8') > PLUGIN_CONFIG_MAX_BYTES) {
        return { error: '配置内容超过 64 KB 上限' };
      }
      const checkVal: boolean | undefined = typeof payload.check === 'boolean' ? payload.check : undefined;
      if (payload.check !== undefined && checkVal === undefined) return { error: 'check 要是布尔' };
      return {
        action,
        plugin_id: id,
        config: cfg,
        ...(checkVal !== undefined ? { check: checkVal } : {}),
      };
    }

    case 'secret_set': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'name', 'value'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const name: string = str(payload.name).trim();
      if (!SECRET_NAME_RE.test(name)) return { error: 'secret_set 的 name 不合法' };
      if (typeof payload.value !== 'string' || !payload.value.trim()) return { error: '密钥不能为空' };
      if (Buffer.byteLength(payload.value, 'utf8') > PLUGIN_SECRET_MAX_BYTES) return { error: '密钥超过 16 KB 上限' };
      return { action, plugin_id: id, name, value: payload.value };
    }

    case 'secret_clear': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'name'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const name: string = str(payload.name).trim();
      if (!SECRET_NAME_RE.test(name)) return { error: 'secret_clear 的 name 不合法' };
      return { action, plugin_id: id, name };
    }

    case 'auth_start':
    case 'auth_logout': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'track_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      return { action, plugin_id: id, ...(tid ? { track_id: tid } : {}) };
    }

    case 'auth_poll': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'session_id', 'track_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const sid: string = str(payload.session_id).trim();
      if (!SESSION_ID_RE.test(sid)) return { error: 'auth_poll 要合法的 session_id' };
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      return { action, plugin_id: id, session_id: sid, ...(tid ? { track_id: tid } : {}) };
    }

    case 'auth_submit': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'session_id', 'track_id', 'pin', 'fields'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const sid: string = str(payload.session_id).trim();
      if (!SESSION_ID_RE.test(sid)) return { error: 'auth_submit 要合法的 session_id' };
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      const out: PluginOpPayload = { action, plugin_id: id, session_id: sid, ...(tid ? { track_id: tid } : {}) };
      if (payload.pin !== undefined) {
        const pin: string = str(payload.pin).trim();
        if (!PIN_RE.test(pin)) return { error: 'PIN 码要是 4 到 12 位纯数字' };
        out.pin = pin;
      }
      if (payload.fields !== undefined) {
        if (!isObj(payload.fields)) return { error: 'fields 要是键值对象' };
        const entries = Object.entries(payload.fields);
        if (entries.length > PLUGIN_FIELDS_MAX) return { error: `fields 最多 ${PLUGIN_FIELDS_MAX} 项` };
        const clean: Record<string, string> = {};
        for (const [k, v] of entries) {
          if (!SECRET_NAME_RE.test(k) || typeof v !== 'string' || v.length > PLUGIN_FIELD_VAL_MAX) {
            return { error: `fields.${k} 不合法` };
          }
          clean[k] = v;
        }
        out.fields = clean;
      }
      if (!out.pin && !out.fields) return { error: 'auth_submit 要提供 pin 或 fields' };
      return out;
    }
  }
}

/** 消费回执后擦除发件箱里含明文密钥或验证码的请求体，与 SQL UPDATE 保持同一契约 */
export function scrubPluginPayload(payload: Record<string, unknown>): Record<string, unknown> {
  const action: string = str(payload.action).trim();
  if (action === 'secret_set') {
    return {
      action: 'secret_set',
      plugin_id: str(payload.plugin_id),
      name: str(payload.name),
      scrubbed: true,
    };
  }
  if (action === 'auth_submit') {
    const tid: string = str(payload.track_id);
    return {
      action: 'auth_submit',
      plugin_id: str(payload.plugin_id),
      ...(tid ? { track_id: tid } : {}),
      scrubbed: true,
    };
  }
  return payload;
}

/** 敏感回执（auth_*、secret_set）的 _data 超过 60 秒即视作已过期，即使后台清理未触发也不再向前端回传 */
export function isSensitivePluginDataExpired(action: unknown, ackedAt: unknown, nowMs: number = Date.now()): boolean {
  if (!isPluginSensitiveDataAction(action)) return false;
  if (!ackedAt) return false;
  const ts: number = ackedAt instanceof Date ? ackedAt.getTime() : Date.parse(String(ackedAt));
  if (!Number.isFinite(ts)) return false;
  return nowMs - ts >= PLUGIN_SENSITIVE_DATA_TTL_MS;
}

/** v80：plugin_op 回执里的结构化结果 data（仅放行普通 JSON 对象） */
export function pluginOpResultOf(v: unknown): PluginOpResultData | undefined {
  if (!isObj(v)) return undefined;
  return v as PluginOpResultData;
}
