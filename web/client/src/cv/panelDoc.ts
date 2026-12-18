/**
 * 严格沙箱插件面板（sandbox="allow-scripts" 无 allow-same-origin）的 srcDoc 拼装、
 * 128 位随机实例令牌、双协议消息校验、加载计数熔断与入站限流器（零 React / DOM 依赖）。
 */
import {
  PANEL_ACTION_RE,
  PANEL_TOOL_RE,
  type PanelEvent,
} from '@shared/api.interface';
import { utf8ByteLength, validatePanelCallArgs, validatePanelStructured } from './panelModel';

export const PANEL_MSG_TAG = '__coveyPanel';
export const PANEL_SLOW_MS = 3000;
export const PANEL_TIMEOUT_MS = 8000;
export const PANEL_MSG_MAX_BYTES = 64 * 1024;
export const PANEL_MSG_RATE_LIMIT = 30;
export const PANEL_MSG_RATE_WINDOW_MS = 1000;

export const PANEL_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; frame-src 'none'; object-src 'none'; worker-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none';";

export type PanelLayoutMode = 'rail' | 'split' | 'sheet';

const SANS_STACK =
  '-apple-system, BlinkMacSystemFont, "Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Noto Sans SC", sans-serif';
const MONO_STACK =
  'ui-monospace, "SF Mono", SFMono-Regular, Menlo, Consolas, "Noto Sans Mono", monospace';

/** 沙箱内部基础暖石/电光蓝语义变量，与工作台深浅双色对齐且不覆写插件自定义类 */
export const PANEL_BASE_CSS = `
:root, [data-theme="light"] {
  --sans: ${SANS_STACK};
  --mono: ${MONO_STACK};
  --bg: #FFFFFF;
  --surface: #FFFFFF;
  --inset: #F7F8FA;
  --cell: #F1F2F5;
  --field: #F1F2F5;
  --hover: #F5F6F8;
  --line: #ECEEEF;
  --line2: #DFE2E7;
  --fg: #1F2124;
  --fg2: #52565F;
  --muted: #646973;
  --brand: #0C6EF2;
  --brand-ink: #0A5ED2;
  --brand-bg: #EDF4FF;
  --brand-fg: #FFFFFF;
  --ok: #117A42;
  --ok-bg: #EAF7F0;
  --warn: #9A4D06;
  --warn-bg: #FDF4E6;
  --err: #BD1E24;
  --err-bg: #FDEEEF;
}
[data-theme="dark"] {
  --bg: #1B1C1F;
  --surface: #232428;
  --inset: #1E1F23;
  --cell: #2C2D32;
  --field: #2C2D32;
  --hover: #292B30;
  --line: #2E3035;
  --line2: #3C3F46;
  --fg: #F3F4F6;
  --fg2: #BCC0C8;
  --muted: #9CA1AC;
  --brand: #146EE6;
  --brand-ink: #6CAEFF;
  --brand-bg: rgba(20, 110, 230, 0.18);
  --brand-fg: #FFFFFF;
  --ok: #58D68D;
  --ok-bg: rgba(46, 184, 107, 0.16);
  --warn: #F8B84E;
  --warn-bg: rgba(240, 156, 46, 0.16);
  --err: #FB898E;
  --err-bg: rgba(234, 89, 94, 0.16);
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  min-height: 100%;
  background: var(--bg);
  color: var(--fg);
  font-family: var(--sans);
  overflow-x: hidden;
  -webkit-font-smoothing: antialiased;
}
body[data-layout="sheet"] button,
body[data-layout="sheet"] select,
body[data-layout="sheet"] input:not([type="checkbox"]):not([type="radio"]):not([type="range"]) {
  min-height: 44px;
}
body[data-layout="sheet"] input,
body[data-layout="sheet"] textarea,
body[data-layout="sheet"] select {
  font-size: 16px;
}
`.trim();

function escapeJsonScript(v: unknown): string {
  return JSON.stringify(v)
    .replace(/</gu, '\\u003c')
    .replace(/>/gu, '\\u003e')
    .replace(/\u2028/gu, '\\u2028')
    .replace(/\u2029/gu, '\\u2029');
}

export interface PanelDocOptions {
  html: string;
  token: string;
  theme: 'light' | 'dark';
  layout: PanelLayoutMode;
  readOnly: boolean;
  pluginId: string;
  panelId: string;
  panelVersion?: string;
  topicNumber?: number;
  topicTitle?: string;
}

/** 构造隔离 iframe 的 srcDoc：兼容完整 HTML 文档与片段，首位注入严格 CSP、语义基线样式与带令牌的桥接 SDK */
export function buildPanelSrcDoc(opts: PanelDocOptions): string {
  const theme: 'light' | 'dark' = opts.theme === 'dark' ? 'dark' : 'light';
  const layout: PanelLayoutMode = opts.layout === 'sheet' ? 'sheet' : opts.layout === 'split' ? 'split' : 'rail';
  const boot = escapeJsonScript({
    token: opts.token,
    theme,
    layout,
    readOnly: Boolean(opts.readOnly),
    pluginId: opts.pluginId,
    panelId: opts.panelId,
    panelVersion: opts.panelVersion ?? '',
    topicNumber: opts.topicNumber ?? 0,
    topicTitle: opts.topicTitle ?? '',
  });

  const bridgeScript = `
(function(){
  var BOOT = ${boot};
  window.COVEY_PANEL_BOOT = BOOT;
  var pending = Object.create(null);
  var listeners = Object.create(null);
  var seq = 1;
  var readySent = false;
  function applyAttrs() {
    var root = document.documentElement;
    if (root) {
      root.setAttribute('data-theme', BOOT.theme);
      root.setAttribute('data-layout', BOOT.layout);
    }
    if (document.body) {
      document.body.setAttribute('data-theme', BOOT.theme);
      document.body.setAttribute('data-layout', BOOT.layout);
    }
  }
  applyAttrs();
  function emit(type, detail) {
    try {
      window.dispatchEvent(new CustomEvent('covey:' + type, { detail: detail }));
    } catch (_e) {}
    var arr = listeners[type];
    if (!arr) return;
    for (var i = 0; i < arr.length; i += 1) {
      try { arr[i](detail); } catch (_e) {}
    }
  }
  function post(payload) {
    try {
      window.parent.postMessage(Object.assign({ ${PANEL_MSG_TAG}: 1, token: BOOT.token }, payload), '*');
    } catch (_e) {}
  }
  window.COVEY_PANEL = {
    boot: BOOT,
    lastSnapshot: null,
    proposeAction: function(prop) {
      var id = 'prop-' + Date.now().toString(36) + '-' + (seq++);
      post(Object.assign({ type: 'propose_action', proposalId: id }, prop || {}));
      return id;
    },
    callReadTool: function(tool, args) {
      var reqId = 'req-' + Date.now().toString(36) + '-' + (seq++);
      return new Promise(function(resolve, reject) {
        pending[reqId] = { resolve: resolve, reject: reject };
        post({ type: 'tool_call_read', reqId: reqId, tool: String(tool || ''), args: args || {} });
      });
    },
    reportUiState: function(st) {
      post(Object.assign({ type: 'ui_state' }, st || {}));
    },
    on: function(type, fn) {
      if (typeof fn !== 'function') return;
      if (!listeners[type]) listeners[type] = [];
      listeners[type].push(fn);
    },
    off: function(type, fn) {
      var arr = listeners[type];
      if (!arr) return;
      listeners[type] = arr.filter(function(x) { return x !== fn; });
    }
  };
  window.addEventListener('message', function(ev) {
    var d = ev && ev.data;
    if (!d || d.${PANEL_MSG_TAG} !== 1 || d.token !== BOOT.token) return;
    if (d.type === 'init' && d.context) {
      Object.assign(BOOT, d.context);
      applyAttrs();
      emit('init', d.context);
    } else if (d.type === 'theme' && (d.theme === 'light' || d.theme === 'dark')) {
      BOOT.theme = d.theme;
      applyAttrs();
      emit('theme', { theme: d.theme });
    } else if (d.type === 'layout' && (d.layout === 'rail' || d.layout === 'split' || d.layout === 'sheet')) {
      BOOT.layout = d.layout;
      applyAttrs();
      emit('layout', { layout: d.layout });
    } else if (d.type === 'readonly') {
      BOOT.readOnly = Boolean(d.readOnly);
      emit('readonly', { readOnly: BOOT.readOnly });
    } else if (d.type === 'snapshot') {
      window.COVEY_PANEL.lastSnapshot = d;
      emit('snapshot', d);
    } else if (d.type === 'event') {
      emit('event', d.event);
    } else if (d.type === 'tool_call_result') {
      var h = pending[d.reqId];
      if (h) {
        delete pending[d.reqId];
        if (d.ok) h.resolve(d.data);
        else h.reject(new Error(d.error || '只读工具调用未返回数据'));
      }
      emit('tool_call_result', d);
    } else if (d.type === 'action_result') {
      emit('action_result', d);
    }
  });
  window.addEventListener('pagehide', function(ev) {
    if (ev && ev.persisted) return;
    post({ type: 'nav' });
  });
  window.addEventListener('error', function(ev) {
    post({ type: 'error', message: String((ev && ev.message) || '脚本执行异常') });
  });
  window.addEventListener('unhandledrejection', function(ev) {
    var reason = ev && ev.reason;
    post({ type: 'error', message: String((reason && reason.message) || reason || '异步执行异常') });
  });
  document.addEventListener('DOMContentLoaded', applyAttrs);
  function sendReady() {
    if (readySent) return;
    readySent = true;
    applyAttrs();
    post({ type: 'ready', sdkVersion: 1 });
  }
  window.addEventListener('load', sendReady);
  if (document.readyState === 'complete') sendReady();
})();`.trim();

  const headInjection =
    `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${PANEL_CSP}">` +
    `<style data-covey-panel-base="1">${PANEL_BASE_CSS}</style>` +
    `<script data-covey-panel-bridge="1">${bridgeScript}</script>`;

  const raw: string = opts.html || '';
  const hasFullDoc: boolean = /<(?:!doctype|html|head|body)\b/iu.test(raw);
  if (!hasFullDoc) {
    return (
      `<!doctype html><html lang="zh-CN" data-theme="${theme}" data-layout="${layout}">` +
      `<head>${headInjection}</head>` +
      `<body data-theme="${theme}" data-layout="${layout}">\n${raw}\n</body></html>`
    );
  }
  let out: string = raw;
  const headOpen: RegExpExecArray | null = /<head\b[^>]*>/iu.exec(out);
  if (headOpen) {
    const pos: number = headOpen.index + headOpen[0].length;
    out = `${out.slice(0, pos)}${headInjection}${out.slice(pos)}`;
  } else {
    const htmlOpen: RegExpExecArray | null = /<html\b[^>]*>/iu.exec(out);
    if (htmlOpen) {
      const pos: number = htmlOpen.index + htmlOpen[0].length;
      out = `${out.slice(0, pos)}<head>${headInjection}</head>${out.slice(pos)}`;
    } else {
      out = `<!doctype html><html lang="zh-CN"><head>${headInjection}</head>${out}</html>`;
    }
  }
  // 给已有 <body> 补上初始 data-theme / data-layout，保证首帧零闪白
  out = out.replace(/<body\b([^>]*)>/iu, (_m, attrs: string) => {
    let next: string = attrs;
    if (!/\bdata-theme\s*=/iu.test(next)) next += ` data-theme="${theme}"`;
    if (!/\bdata-layout\s*=/iu.test(next)) next += ` data-layout="${layout}"`;
    return `<body${next}>`;
  });
  return out;
}

export interface PanelProposal {
  proposalId: string;
  mode: 'send' | 'draft';
  action: string;
  title: string;
  summary: string;
  promptText: string;
  structured?: Record<string, unknown>;
  highRisk?: boolean;
  /** 兼容静态面板脚手架的 steer_request 协议，用于回发 rpc_result */
  compatReqId?: string;
}

export type PanelToHostMsg =
  | { type: 'ready'; sdkVersion: number }
  | { type: 'nav' }
  | { type: 'error'; message: string }
  | { type: 'ui_state'; badge?: string; subtitle?: string; dirtyDraftCount?: number }
  | { type: 'tool_call_read'; reqId: string; tool: string; args: Record<string, unknown> }
  | { type: 'propose_action'; proposal: PanelProposal };

export type HostToPanelMsg =
  | {
      type: 'init';
      topic_id: string;
      context: {
        theme: 'light' | 'dark';
        layout: PanelLayoutMode;
        readOnly: boolean;
        topicNumber: number;
        topicTitle: string;
        pluginId: string;
        panelId: string;
        panelVersion: string;
      };
    }
  | { type: 'theme'; theme: 'light' | 'dark' }
  | { type: 'layout'; layout: PanelLayoutMode }
  | { type: 'readonly'; readOnly: boolean }
  | { type: 'snapshot'; seq: number; events: PanelEvent[]; truncated?: boolean }
  | { type: 'event'; event: PanelEvent }
  | { type: 'tool_call_result'; reqId: string; ok: boolean; data?: unknown; error?: string }
  | { type: 'action_result'; proposalId: string; status: 'sent' | 'drafted' | 'cancelled' | 'failed'; message?: string }
  | { type: 'rpc_result'; req_id: string; ok: boolean; message?: string };

function cleanText(raw: unknown, maxLen: number, keepNewlines = false): string {
  if (typeof raw !== 'string') return '';
  const cleaned: string = keepNewlines
    ? raw.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/gu, '').trim()
    : raw.replace(/[\u0000-\u001f\u007f]/gu, ' ').replace(/\s+/gu, ' ').trim();
  const arr: string[] = Array.from(cleaned);
  if (arr.length <= maxLen) return cleaned;
  return maxLen > 1 ? `${arr.slice(0, maxLen - 1).join('')}…` : '…';
}

/** 校验并解析沙箱发往宿主的消息：限 64 KiB、核对 128 位令牌，仅放行白名单类型（兼容官方脚手架 steer_request） */
export function parsePanelMessage(raw: unknown, expectedToken: string): PanelToHostMsg | null {
  if (!expectedToken || !raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  if (o[PANEL_MSG_TAG] !== 1 || o.token !== expectedToken || typeof o.type !== 'string') return null;
  try {
    if (utf8ByteLength(JSON.stringify(raw)) > PANEL_MSG_MAX_BYTES) return null;
  } catch {
    return null;
  }
  switch (o.type) {
    case 'ready': {
      const sdkVersion = typeof o.sdkVersion === 'number' ? o.sdkVersion : typeof o.sdk_version === 'number' ? o.sdk_version : 1;
      return { type: 'ready', sdkVersion };
    }
    case 'nav':
      return { type: 'nav' };
    case 'error':
      return { type: 'error', message: cleanText(o.message, 300) || '面板脚本执行异常' };
    case 'ui_state': {
      const badge: string = cleanText(o.badge, 32);
      const subtitle: string = cleanText(o.subtitle, 120);
      const dirty: number | undefined = typeof o.dirtyDraftCount === 'number' && Number.isFinite(o.dirtyDraftCount) && o.dirtyDraftCount >= 0
        ? Math.floor(o.dirtyDraftCount)
        : undefined;
      return {
        type: 'ui_state',
        ...(badge ? { badge } : {}),
        ...(subtitle ? { subtitle } : {}),
        ...(dirty !== undefined ? { dirtyDraftCount: dirty } : {}),
      };
    }
    case 'tool_call_read': {
      const reqId: string = cleanText(o.reqId, 80);
      const tool: string = typeof o.tool === 'string' ? o.tool.trim() : '';
      if (!reqId || !PANEL_TOOL_RE.test(tool)) return null;
      const argsRes = validatePanelCallArgs(o.args);
      if (!argsRes.ok) return null;
      return { type: 'tool_call_read', reqId, tool, args: argsRes.args };
    }
    case 'propose_action': {
      const proposalId: string = cleanText(o.proposalId, 64) || `prop-${Date.now().toString(36)}`;
      const promptText: string = cleanText(o.promptText, 12000, true);
      if (!promptText) return null;
      const rawAction: string = typeof o.action === 'string' ? o.action.trim() : '';
      const action: string = PANEL_ACTION_RE.test(rawAction) ? rawAction : 'panel_action';
      const structRes = validatePanelStructured(o.structured);
      return {
        type: 'propose_action',
        proposal: {
          proposalId,
          mode: o.mode === 'draft' ? 'draft' : 'send',
          action,
          title: cleanText(o.title, 80) || '来自插件面板的发回提案',
          summary: cleanText(o.summary, 200),
          promptText,
          ...(structRes.ok && structRes.value ? { structured: structRes.value } : {}),
          ...(o.highRisk === true ? { highRisk: true } : {}),
        },
      };
    }
    case 'steer_request': {
      const promptText: string = cleanText(o.text, 12000, true);
      if (!promptText) return null;
      const reqId: string = cleanText(o.req_id, 64) || `req-${Date.now().toString(36)}`;
      const summary: string = cleanText(o.summary, 80);
      return {
        type: 'propose_action',
        proposal: {
          proposalId: cleanText(o.idempotency_key, 64) || reqId,
          compatReqId: reqId,
          mode: 'send',
          action: 'steer_request',
          title: summary || '发送面板补充消息',
          summary,
          promptText,
        },
      };
    }
    default:
      return null;
  }
}

export interface PanelTokenEntry {
  loads: number;
  ready: boolean;
  navBlocked: boolean;
  scriptError: boolean;
  syncedTheme: 'light' | 'dark';
  syncedLayout: PanelLayoutMode;
  syncedReadOnly: boolean;
}

export interface PanelLoadTracker {
  setActive(token: string, boot: { theme: 'light' | 'dark'; layout: PanelLayoutMode; readOnly: boolean }): PanelTokenEntry;
  get(token: string, boot: { theme: 'light' | 'dark'; layout: PanelLayoutMode; readOnly: boolean }): PanelTokenEntry;
  isActive(token: string): boolean;
  onLoad(token: string, boot: { theme: 'light' | 'dark'; layout: PanelLayoutMode; readOnly: boolean }): { loads: number; navBlocked: boolean } | null;
}

/** 按随机实例令牌独立追踪沙箱加载计数：首次 load 正常，第二次起立即熔断为异常导航 */
export function createPanelLoadTracker(maxEntries = 4): PanelLoadTracker {
  const map = new Map<string, PanelTokenEntry>();
  let activeToken = '';
  const ensure = (
    token: string,
    boot: { theme: 'light' | 'dark'; layout: PanelLayoutMode; readOnly: boolean },
  ): PanelTokenEntry => {
    const hit = map.get(token);
    if (hit) return hit;
    const fresh: PanelTokenEntry = {
      loads: 0,
      ready: false,
      navBlocked: false,
      scriptError: false,
      syncedTheme: boot.theme,
      syncedLayout: boot.layout,
      syncedReadOnly: boot.readOnly,
    };
    map.set(token, fresh);
    while (map.size > Math.max(2, maxEntries)) {
      const oldest: string | undefined = map.keys().next().value;
      if (oldest === undefined || oldest === activeToken) break;
      map.delete(oldest);
    }
    return fresh;
  };
  return {
    setActive(token, boot) {
      activeToken = token;
      return ensure(token, boot);
    },
    get(token, boot) {
      return ensure(token, boot);
    },
    isActive(token) {
      return Boolean(token) && token === activeToken;
    },
    onLoad(token, boot) {
      if (!token || token !== activeToken) return null;
      const st = ensure(token, boot);
      if (st.navBlocked || st.scriptError) return null;
      st.loads += 1;
      if (st.loads >= 2) {
        st.navBlocked = true;
        return { loads: st.loads, navBlocked: true };
      }
      return { loads: st.loads, navBlocked: false };
    },
  };
}

export function canPushPanelMessage(st: Pick<PanelTokenEntry, 'loads' | 'navBlocked' | 'ready' | 'scriptError'>): boolean {
  return st.loads === 1 && !st.navBlocked && !st.scriptError && st.ready;
}

/** 单实例滑动窗口限流（默认 30 条/秒），防止恶意脚本死循环打垮宿主主线程 */
export function createPanelRateLimiter(
  maxPerWindow = PANEL_MSG_RATE_LIMIT,
  windowMs = PANEL_MSG_RATE_WINDOW_MS,
): { allow: (nowMs?: number) => boolean; reset: () => void } {
  let stamps: number[] = [];
  return {
    allow(nowMs = Date.now()): boolean {
      stamps = stamps.filter((t: number) => nowMs - t < windowMs);
      if (stamps.length >= maxPerWindow) return false;
      stamps.push(nowMs);
      return true;
    },
    reset(): void {
      stamps = [];
    },
  };
}

/** 生成 128 位随机实例通信令牌 */
export function createPanelToken(): string {
  const c = typeof globalThis !== 'undefined'
    ? (globalThis as { crypto?: { getRandomValues?: (arr: Uint8Array) => Uint8Array; randomUUID?: () => string } }).crypto
    : undefined;
  if (c?.getRandomValues) {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    return Array.from(bytes, (b: number) => b.toString(16).padStart(2, '0')).join('');
  }
  if (c?.randomUUID) return c.randomUUID().replace(/-/gu, '');
  return `cvp${Date.now().toString(16)}${Math.random().toString(16).slice(2, 18)}`;
}
