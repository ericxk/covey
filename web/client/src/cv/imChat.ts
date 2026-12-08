/**
 * 通用 im_chat 聊天客户端纯逻辑（零 React/DOM 依赖，单测见 web/scripts/im-chat.test.mjs）：
 * - 外边界一次校验并归一化 8 个 im_* RPC 回包与三态发信回执；
 * - 幂等 client_msg_id 生成（cvm_ + 24 位随机十六进制）；
 * - 5 分钟按群成员缓存判断、@ 触发解析/插词/高亮切分与未使用 mention 清理；
 * - 消息流去重合并与本地发送态对账；
 * - 活跃 3 秒 / 脏提示 12 秒 / 列表 10 秒 / 切走或后台 0 QPS 轮询策略；
 * - 转给管家 / 开新话题草稿格式化（仅预填草稿，绝不自动发送）。
 */
import type {
  PluginImMention,
  PluginImSendResult,
  PluginImTarget,
  PluginWorkbenchRpcResult,
} from '@shared/api.interface';
import { safeHttpsUrl } from './plugins';

export type ImChatFilter = 'all' | 'dm' | 'group';

export const IM_MSG_POLL_ACTIVE_MS = 3_000;
export const IM_MSG_POLL_DIRTY_BACKOFF_MS = 12_000;
export const IM_CHAT_LIST_POLL_MS = 10_000;
export const IM_DIRTY_DEBOUNCE_MS = 250;
export const IM_SEARCH_DEBOUNCE_MS = 500;
export const IM_MEMBER_CACHE_TTL_MS = 5 * 60 * 1000;

export const CLIENT_MSG_ID_RE = /^cvm_[0-9a-f]{24}$/u;

export interface ImChatSummary {
  chatId: string;
  chatType: 'dm' | 'group' | 'topic';
  title: string;
  subtitle: string;
  avatarFallback: string;
  peerId: string;
  peerKind: string;
  muted: boolean;
  external: boolean;
  unreadHint: 'none' | 'dot' | 'count';
  unreadCount: number;
  lastSnippet: string;
  lastTs: number | string;
  dirty: boolean;
  openUrl: string | null;
}

export interface ImContact {
  contactId: string;
  kind: 'user' | 'bot';
  name: string;
  subtitle: string;
  avatarFallback: string;
  existingChatId: string;
  hasChatted: boolean;
  isExternal: boolean;
  hint: string;
}

export interface ImAttachment {
  kind: string;
  name: string;
  sizeBytes?: number;
  durationSec?: number;
  summary: string;
}

export interface ImReplyRef {
  msgId: string;
  senderName: string;
  snippet: string;
}

export type ImLocalSendState = 'sending' | 'sent' | 'not_sent' | 'uncertain';

export interface ImMessage {
  msgId: string;
  sender: {
    id: string;
    name: string;
    kind: 'user' | 'bot' | 'system';
    isSelf: boolean;
  };
  msgType: string;
  text: string;
  mentions: PluginImMention[];
  replyTo?: ImReplyRef;
  threadId: string;
  attachments: ImAttachment[];
  createdAt: number | string;
  updatedAt?: number | string;
  deleted: boolean;
  openUrl: string | null;
  /** 仅前端内存态：记录本页刚发出的消息回执三态，不落库 */
  localStatus?: ImLocalSendState;
  clientMsgId?: string;
  statusNote?: string;
  replayed?: boolean;
  retryable?: boolean;
}

export interface ImMember {
  id: string;
  name: string;
  kind: 'user' | 'bot';
  subtitle: string;
  isAll?: boolean;
}

export interface ImRpcErrorInfo {
  errorCode: string;
  errorText: string;
  missingScopes: string[];
  reauthHint: string;
  retryAfterSeconds?: number;
  isPermissionOrAuth: boolean;
}

export interface ImOpenDmDraft {
  chatId: string;
  draftTarget?: PluginImTarget;
  title: string;
  subtitle: string;
  hasHistory: boolean;
  openUrl: string | null;
}

export interface ImPollIntervals {
  msgMs: number | null;
  listMs: number | null;
}

function asObj(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function asStr(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v.trim() : fallback;
}

function asBool(v: unknown): boolean {
  return v === true;
}

function asNum(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isFinite(v) ? v : undefined;
}

function asTs(v: unknown): number | string {
  if (typeof v === 'number' && Number.isFinite(v)) return v;
  if (typeof v === 'string') return v.trim();
  return '';
}

function fallbackChar(name: string, fallback = '?'): string {
  const clean: string = name.trim();
  if (!clean) return fallback;
  return Array.from(clean)[0] ?? fallback;
}

/** 构造四层幂等发信 client_msg_id：固定 `cvm_` + 24 位随机十六进制（总长 28 <= 50） */
export function createClientMsgId(randomHex24?: () => string): string {
  if (randomHex24) {
    const raw: string = randomHex24().toLowerCase().replace(/[^0-9a-f]/gu, '');
    if (raw.length >= 24) return `cvm_${raw.slice(0, 24)}`;
  }
  const bytes = new Uint8Array(12);
  if (typeof globalThis.crypto?.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  let hex = '';
  for (const b of bytes) {
    hex += b.toString(16).padStart(2, '0');
  }
  return `cvm_${hex}`;
}

/** 提取结构化 RPC 错误信息（特别识别 -32008 permission_denied 与 -32003 auth_expired） */
export function extractRpcError(raw: PluginWorkbenchRpcResult | PluginImSendResult | undefined): ImRpcErrorInfo | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = raw as Record<string, unknown>;
  const code: string = asStr(o.error_code);
  const text: string = asStr(o.error_text);
  const okFlag: boolean = o.ok !== false;
  const hasScopes: boolean = Array.isArray(o.missing_scopes) && o.missing_scopes.length > 0;
  const reauthHint: string = asStr(o.reauth_hint);
  if (okFlag && !code && !hasScopes && !reauthHint) return null;
  const missingScopes: string[] = Array.isArray(o.missing_scopes)
    ? o.missing_scopes.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((s: string) => s.trim())
    : [];
  const retryAfter: number | undefined = asNum(o.retry_after_seconds);
  const lowerCode: string = code.toLowerCase();
  const isPermissionOrAuth: boolean =
    lowerCode === 'permission_denied'
    || lowerCode === 'auth_expired'
    || lowerCode === '-32008'
    || lowerCode === '-32003'
    || missingScopes.length > 0
    || Boolean(reauthHint);
  return {
    errorCode: code || (isPermissionOrAuth ? 'permission_denied' : 'rpc_error'),
    errorText: text || (isPermissionOrAuth ? '当前缺少所需权限或登录已失效' : '请求暂时没成功'),
    missingScopes,
    reauthHint,
    ...(retryAfter && retryAfter > 0 ? { retryAfterSeconds: retryAfter } : {}),
    isPermissionOrAuth,
  };
}

function normalizeChat(raw: unknown): ImChatSummary | null {
  const o = asObj(raw);
  const chatId: string = asStr(o.chat_id);
  if (!chatId) return null;
  const rawType: string = asStr(o.chat_type);
  const chatType: ImChatSummary['chatType'] = rawType === 'dm' || rawType === 'topic' ? rawType : 'group';
  const title: string = asStr(o.title) || chatId;
  const rawHint: string = asStr(o.unread_hint);
  const unreadHint: ImChatSummary['unreadHint'] = rawHint === 'dot' || rawHint === 'count' ? rawHint : 'none';
  return {
    chatId,
    chatType,
    title,
    subtitle: asStr(o.subtitle),
    avatarFallback: asStr(o.avatar_fallback) || fallbackChar(title),
    peerId: asStr(o.peer_id),
    peerKind: asStr(o.peer_kind),
    muted: asBool(o.muted),
    external: asBool(o.external),
    unreadHint,
    unreadCount: Math.max(0, Math.floor(asNum(o.unread_count) ?? 0)),
    lastSnippet: asStr(o.last_snippet),
    lastTs: asTs(o.last_ts),
    dirty: asBool(o.dirty),
    openUrl: safeHttpsUrl(asStr(o.open_url)),
  };
}

export function parseImChatsResult(raw: PluginWorkbenchRpcResult | undefined): {
  notModified: boolean;
  chats: ImChatSummary[];
  nextCursor: string;
  hasMore: boolean;
  rev: string;
  readonlyNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { notModified: false, chats: [], nextCursor: '', hasMore: false, rev: '', readonlyNotice: '', error };
  }
  const chats: ImChatSummary[] = (Array.isArray(raw?.chats) ? raw.chats : [])
    .map(normalizeChat)
    .filter((c): c is ImChatSummary => c !== null);
  return {
    notModified: raw?.not_modified === true,
    chats,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    rev: asStr(raw?.rev),
    readonlyNotice: asStr(raw?.readonly_notice),
    error: null,
  };
}

export function parseImContactsResult(raw: PluginWorkbenchRpcResult | undefined): {
  contacts: ImContact[];
  hasMore: boolean;
  indexDelayNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { contacts: [], hasMore: false, indexDelayNotice: '', error };
  const contacts: ImContact[] = [];
  for (const item of Array.isArray(raw?.contacts) ? raw.contacts : []) {
    const o = asObj(item);
    const contactId: string = asStr(o.contact_id);
    if (!contactId) continue;
    const name: string = asStr(o.name) || contactId;
    const existingChatId: string = asStr(o.existing_chat_id);
    contacts.push({
      contactId,
      kind: asStr(o.kind) === 'bot' ? 'bot' : 'user',
      name,
      subtitle: asStr(o.subtitle),
      avatarFallback: asStr(o.avatar_fallback) || fallbackChar(name),
      existingChatId,
      hasChatted: asBool(o.has_chatted) || Boolean(existingChatId),
      isExternal: asBool(o.is_external),
      hint: asStr(o.hint),
    });
  }
  return {
    contacts,
    hasMore: raw?.has_more === true,
    indexDelayNotice: asStr(raw?.index_delay_notice),
    error: null,
  };
}

export function parseImChatsSearchResult(raw: PluginWorkbenchRpcResult | undefined): {
  chats: ImChatSummary[];
  nextCursor: string;
  hasMore: boolean;
  indexDelayNotice: string;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { chats: [], nextCursor: '', hasMore: false, indexDelayNotice: '', error };
  const chats: ImChatSummary[] = (Array.isArray(raw?.chats) ? raw.chats : [])
    .map(normalizeChat)
    .filter((c): c is ImChatSummary => c !== null);
  return {
    chats,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    indexDelayNotice: asStr(raw?.index_delay_notice),
    error: null,
  };
}

export function parseImOpenDmResult(raw: PluginWorkbenchRpcResult | undefined, fallbackContact: ImContact): {
  draft: ImOpenDmDraft | null;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) return { draft: null, error };
  const chatId: string = asStr(raw?.chat_id);
  const rawTarget = raw?.draft_target;
  const draftTarget: PluginImTarget | undefined =
    rawTarget && rawTarget.kind === 'contact' && typeof rawTarget.contact_id === 'string' && rawTarget.contact_id
      ? { kind: 'contact', contact_id: rawTarget.contact_id }
      : !chatId
        ? { kind: 'contact', contact_id: fallbackContact.contactId }
        : undefined;
  return {
    draft: {
      chatId,
      ...(draftTarget ? { draftTarget } : {}),
      title: asStr(raw?.title) || fallbackContact.name,
      subtitle: asStr(raw?.subtitle) || fallbackContact.subtitle,
      hasHistory: raw?.has_history === true || Boolean(chatId),
      openUrl: safeHttpsUrl(asStr(raw?.open_url)),
    },
    error: null,
  };
}

function normalizeMentions(raw: unknown): PluginImMention[] {
  if (!Array.isArray(raw)) return [];
  const out: PluginImMention[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const id: string = asStr(o.id);
    const name: string = asStr(o.name);
    if (!id || !name) continue;
    out.push({ id, name, ...(o.is_all === true ? { is_all: true } : {}) });
  }
  return out;
}

function normalizeAttachments(raw: unknown): ImAttachment[] {
  if (!Array.isArray(raw)) return [];
  const out: ImAttachment[] = [];
  for (const item of raw) {
    const o = asObj(item);
    const kind: string = asStr(o.kind) || 'file';
    const name: string = asStr(o.name);
    const summary: string = asStr(o.summary) || name || `[${kind}]`;
    const sizeBytes: number | undefined = asNum(o.size_bytes);
    const durationSec: number | undefined = asNum(o.duration_sec);
    out.push({
      kind,
      name: name || summary,
      ...(sizeBytes !== undefined ? { sizeBytes } : {}),
      ...(durationSec !== undefined ? { durationSec } : {}),
      summary,
    });
  }
  return out;
}

function normalizeMessage(raw: unknown): ImMessage | null {
  const o = asObj(raw);
  const msgId: string = asStr(o.msg_id);
  if (!msgId) return null;
  const s = asObj(o.sender);
  const rawKind: string = asStr(s.kind);
  const senderKind: ImMessage['sender']['kind'] = rawKind === 'bot' || rawKind === 'system' ? rawKind : 'user';
  const r = asObj(o.reply_to);
  const replyMsgId: string = asStr(r.msg_id);
  const replyTo: ImReplyRef | undefined = replyMsgId
    ? { msgId: replyMsgId, senderName: asStr(r.sender_name), snippet: asStr(r.snippet) }
    : undefined;
  return {
    msgId,
    sender: {
      id: asStr(s.id),
      name: asStr(s.name) || (asBool(s.is_self) ? '我' : '成员'),
      kind: senderKind,
      isSelf: asBool(s.is_self),
    },
    msgType: asStr(o.msg_type) || 'text',
    text: typeof o.text === 'string' ? o.text : '',
    mentions: normalizeMentions(o.mentions),
    ...(replyTo ? { replyTo } : {}),
    threadId: asStr(o.thread_id),
    attachments: normalizeAttachments(o.attachments),
    createdAt: asTs(o.created_at),
    ...(o.updated_at !== undefined ? { updatedAt: asTs(o.updated_at) } : {}),
    deleted: asBool(o.deleted),
    openUrl: safeHttpsUrl(asStr(o.open_url)),
  };
}

export function parseImMessagesResult(raw: PluginWorkbenchRpcResult | undefined): {
  chatId: string;
  messages: ImMessage[];
  nextCursor: string;
  hasMore: boolean;
  latestMsgId: string;
  readonlyPreserved: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { chatId: '', messages: [], nextCursor: '', hasMore: false, latestMsgId: '', readonlyPreserved: true, error };
  }
  const messages: ImMessage[] = (Array.isArray(raw?.messages) ? raw.messages : [])
    .map(normalizeMessage)
    .filter((m): m is ImMessage => m !== null);
  const latestMsgId: string = asStr(raw?.latest_msg_id) || (messages.length ? messages[messages.length - 1].msgId : '');
  return {
    chatId: asStr(raw?.chat_id),
    messages,
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    latestMsgId,
    readonlyPreserved: raw?.readonly_preserved !== false,
    error: null,
  };
}

export function parseImMembersResult(raw: PluginWorkbenchRpcResult | undefined): {
  members: ImMember[];
  total?: number;
  truncated: boolean;
  truncatedNotice: string;
  nextCursor: string;
  hasMore: boolean;
  error: ImRpcErrorInfo | null;
} {
  const error = extractRpcError(raw);
  if (error) {
    return { members: [], truncated: false, truncatedNotice: '', nextCursor: '', hasMore: false, error };
  }
  const members: ImMember[] = [];
  for (const item of Array.isArray(raw?.members) ? raw.members : []) {
    const o = asObj(item);
    const id: string = asStr(o.id);
    const name: string = asStr(o.name);
    if (!id || !name) continue;
    members.push({
      id,
      name,
      kind: asStr(o.kind) === 'bot' ? 'bot' : 'user',
      subtitle: asStr(o.subtitle),
    });
  }
  const total: number | undefined = asNum(raw?.total);
  return {
    members,
    ...(total !== undefined ? { total } : {}),
    truncated: raw?.truncated === true,
    truncatedNotice: asStr(raw?.truncated_notice),
    nextCursor: asStr(raw?.next_cursor),
    hasMore: raw?.has_more === true,
    error: null,
  };
}

/** 归一化三态发信回执：超时或非结构化异常一律归为 UNCERTAIN 且禁止自动重发 */
export function parseImSendResult(
  raw: PluginImSendResult | undefined,
  phase: 'done' | 'failed' | 'unsent' | 'timeout',
  fallbackMessage = '',
): {
  outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
  msgId: string;
  chatId: string;
  createdAt: number | string;
  replayed: boolean;
  retryable: boolean;
  error: ImRpcErrorInfo | null;
} {
  if (phase === 'unsent') {
    return {
      outcome: 'NOT_SENT',
      msgId: '',
      chatId: '',
      createdAt: '',
      replayed: false,
      retryable: true,
      error: {
        errorCode: 'network_unsent',
        errorText: fallbackMessage || '请求未发到服务端，可以重试',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  if (phase === 'timeout' || !raw || typeof raw !== 'object') {
    return {
      outcome: 'UNCERTAIN',
      msgId: '',
      chatId: '',
      createdAt: '',
      replayed: false,
      retryable: false,
      error: {
        errorCode: phase === 'timeout' ? 'send_timeout' : 'send_uncertain',
        errorText: fallbackMessage || '发送状态不确定，请勿盲目重发，建议先刷新消息流核实',
        missingScopes: [],
        reauthHint: '',
        isPermissionOrAuth: false,
      },
    };
  }
  const outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN' =
    raw.outcome === 'SENT' || raw.outcome === 'NOT_SENT' || raw.outcome === 'UNCERTAIN'
      ? raw.outcome
      : 'UNCERTAIN';
  const err = outcome === 'SENT' ? null : (extractRpcError(raw) ?? {
    errorCode: raw.error_code || (outcome === 'NOT_SENT' ? 'send_not_sent' : 'send_uncertain'),
    errorText: raw.error_text || fallbackMessage || (outcome === 'NOT_SENT' ? '消息未发出' : '发送状态不确定，请勿盲目重发'),
    missingScopes: Array.isArray(raw.missing_scopes) ? raw.missing_scopes : [],
    reauthHint: raw.reauth_hint || '',
    isPermissionOrAuth: raw.error_code === 'permission_denied' || raw.error_code === 'auth_expired',
  });
  return {
    outcome,
    msgId: asStr(raw.msg_id),
    chatId: asStr(raw.chat_id),
    createdAt: asTs(raw.created_at),
    replayed: raw.replayed === true,
    retryable: outcome === 'NOT_SENT' ? raw.retryable === true : false,
    error: err,
  };
}

/** 合并消息列表（replace / prepend 更早历史 / append 增量新消息），按 msgId 去重并保留本地待确认/不确定回执 */
export function mergeMessages(
  existing: readonly ImMessage[],
  incoming: readonly ImMessage[],
  mode: 'replace' | 'prepend' | 'append',
): ImMessage[] {
  const incomingIds = new Set<string>(incoming.map((m: ImMessage) => m.msgId));
  if (mode === 'replace') {
    // 保留尚未在远端回流里出现的本地发送中/不确定/未发出卡片
    const localKeep: ImMessage[] = existing.filter(
      (m: ImMessage) => m.localStatus && m.localStatus !== 'sent' && !incomingIds.has(m.msgId),
    );
    return dedupeOrdered([...incoming, ...localKeep]);
  }
  if (mode === 'prepend') {
    const existingIds = new Set<string>(existing.map((m: ImMessage) => m.msgId));
    const older: ImMessage[] = incoming.filter((m: ImMessage) => !existingIds.has(m.msgId));
    return [...older, ...existing];
  }
  // append：更新已存在的同 msgId，把新消息追加在末尾
  if (!incoming.length) return [...existing];
  const incomingById = new Map<string, ImMessage>(incoming.map((m: ImMessage) => [m.msgId, m]));
  const updated: ImMessage[] = existing.map((m: ImMessage) => {
    const fresh = incomingById.get(m.msgId);
    if (!fresh) return m;
    // 若本地刚发出的消息已被远端增量带回，保留 ✓ 已发出轻标记
    return m.localStatus === 'sent'
      ? { ...fresh, localStatus: 'sent', clientMsgId: m.clientMsgId, statusNote: m.statusNote, replayed: m.replayed }
      : fresh;
  });
  const seen = new Set<string>(updated.map((m: ImMessage) => m.msgId));
  for (const m of incoming) {
    if (!seen.has(m.msgId)) {
      seen.add(m.msgId);
      updated.push(m);
    }
  }
  return updated;
}

function dedupeOrdered(list: readonly ImMessage[]): ImMessage[] {
  const seen = new Set<string>();
  const out: ImMessage[] = [];
  for (const m of list) {
    if (seen.has(m.msgId)) continue;
    seen.add(m.msgId);
    out.push(m);
  }
  return out;
}

/** 计算活跃轮询周期：切走或切后台立即停定时器（0 QPS）；开启脏提示静默退让至 12 秒 */
export function computeImPollIntervals(opts: {
  active: boolean;
  visible: boolean;
  hasSelectedChat: boolean;
  dirtyHintRealtime: boolean;
  degraded?: 'ok' | 'high' | 'critical';
}): ImPollIntervals {
  if (!opts.active || !opts.visible) return { msgMs: null, listMs: null };
  const factor: number = opts.degraded === 'critical' ? 2 : opts.degraded === 'high' ? 1.5 : 1;
  const baseMsg: number = opts.dirtyHintRealtime ? IM_MSG_POLL_DIRTY_BACKOFF_MS : IM_MSG_POLL_ACTIVE_MS;
  return {
    msgMs: opts.hasSelectedChat ? Math.round(baseMsg * factor) : null,
    listMs: Math.round(IM_CHAT_LIST_POLL_MS * factor),
  };
}

/** 群成员缓存是否仍在 5 分钟有效期内 */
export function isMemberCacheFresh(fetchedAtMs: number | undefined, nowMs: number = Date.now()): boolean {
  if (typeof fetchedAtMs !== 'number' || !Number.isFinite(fetchedAtMs)) return false;
  return nowMs - fetchedAtMs >= 0 && nowMs - fetchedAtMs < IM_MEMBER_CACHE_TTL_MS;
}

/** 在本地缓存的群成员列表中按关键词筛选（0 QPS），支持在群聊头部注入 @所有人 */
export function filterMembersLocal(
  members: readonly ImMember[],
  query: string,
  opts: { allowMentionAll?: boolean; totalCount?: number } = {},
): ImMember[] {
  const list: ImMember[] = [];
  if (opts.allowMentionAll) {
    list.push({
      id: 'all',
      name: '所有人',
      kind: 'user',
      subtitle: opts.totalCount ? `通知群内全部 ${opts.totalCount} 位成员` : '通知群内全部成员',
      isAll: true,
    });
  }
  for (const m of members) list.push(m);
  const q: string = query.trim().toLowerCase();
  if (!q) return list;
  return list.filter(
    (m: ImMember) =>
      m.name.toLowerCase().includes(q)
      || m.subtitle.toLowerCase().includes(q)
      || (m.isAll && ('all'.includes(q) || '所有人'.includes(q))),
  );
}

/** 检测光标前的 `@查询词` 触发区间 */
export function detectAtTrigger(
  text: string,
  cursorPos: number,
): { start: number; end: number; query: string } | null {
  const safeCursor: number = Math.max(0, Math.min(text.length, cursorPos));
  const before: string = text.slice(0, safeCursor);
  const m: RegExpExecArray | null = /(?:^|[\s\n])@([^\s@]*)$/u.exec(before);
  if (!m) return null;
  const query: string = m[1] ?? '';
  const atIndex: number = safeCursor - query.length - 1;
  if (atIndex < 0 || text[atIndex] !== '@') return null;
  return { start: atIndex, end: safeCursor, query };
}

/** 选中群成员后将 `@查询词` 替换为 `@名字 ` 并记录结构化 mention */
export function applyMentionPick(
  text: string,
  trigger: { start: number; end: number },
  member: Pick<ImMember, 'id' | 'name' | 'isAll'>,
  currentMentions: readonly PluginImMention[],
): { nextText: string; nextCursor: number; nextMentions: PluginImMention[] } {
  const token = `@${member.name} `;
  const nextText = `${text.slice(0, trigger.start)}${token}${text.slice(trigger.end)}`;
  const nextCursor: number = trigger.start + token.length;
  const exists: boolean = currentMentions.some((m: PluginImMention) => m.id === member.id);
  const nextMentions: PluginImMention[] = exists
    ? [...currentMentions]
    : [...currentMentions, { id: member.id, name: member.name, ...(member.isAll ? { is_all: true } : {}) }];
  return { nextText, nextCursor, nextMentions };
}

/** 仅保留正文里仍然存在的 `@名字` 结构化提及，避免删字后残留脏 mention */
export function pruneUnusedMentions(
  text: string,
  mentions: readonly PluginImMention[],
): PluginImMention[] {
  if (!mentions.length) return [];
  return mentions.filter((m: PluginImMention) => text.includes(`@${m.name}`));
}

/** 将消息正文安全切分为纯文本与 `@高亮` 片段（纯 React 渲染，绝不拼接 HTML） */
export function splitMentionSegments(
  text: string,
  mentions?: readonly PluginImMention[],
): Array<{ text: string; isMention: boolean }> {
  if (!text) return [];
  const names: string[] = (mentions ?? [])
    .map((m: PluginImMention) => m.name.trim())
    .filter(Boolean)
    .sort((a: string, b: string) => b.length - a.length);
  const escapedNames: string[] = names.map((n: string) => n.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&'));
  const pattern: string = escapedNames.length
    ? `(@(?:${escapedNames.join('|')})|@[^\\s@，。,.!?;:：；！？]+)`
    : '(@[^\\s@，。,.!?;:：；！？]+)';
  const re = new RegExp(pattern, 'gu');
  const out: Array<{ text: string; isMention: boolean }> = [];
  let last = 0;
  let match: RegExpExecArray | null = re.exec(text);
  while (match !== null) {
    if (match.index > last) {
      out.push({ text: text.slice(last, match.index), isMention: false });
    }
    out.push({ text: match[0], isMention: true });
    last = match.index + match[0].length;
    match = re.exec(text);
  }
  if (last < text.length) {
    out.push({ text: text.slice(last), isMention: false });
  }
  return out;
}

/** 格式化消息引用草稿（用于「转给管家」与「开新话题」，只预填草稿不自动发） */
export function formatImMessageDraft(opts: {
  appTitle: string;
  chatTitle: string;
  senderName: string;
  text: string;
  openUrl?: string | null;
}): string {
  const head = `【${opts.appTitle} · ${opts.chatTitle}】${opts.senderName}：`;
  const lines: string[] = [head, opts.text.trim() || '（附件消息）'];
  const link: string | null = safeHttpsUrl(opts.openUrl);
  if (link) lines.push(`原会话：${link}`);
  lines.push('', '请帮我跟进这条消息：');
  return lines.join('\n');
}

/** 格式化附件字节大小 */
export function formatAttachmentSize(bytes: number | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 格式化音视频时长 */
export function formatDuration(sec: number | undefined): string {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec <= 0) return '';
  const total: number = Math.round(sec);
  const m: number = Math.floor(total / 60);
  const s: number = total % 60;
  return m > 0 ? `${m}:${String(s).padStart(2, '0')}` : `${s}s`;
}

/** 确定性头像色调索引（0..4），对应 CSS 暖石语义色板，无硬编码 hex */
export function avatarToneIndex(seed: string): number {
  let h = 0;
  for (let i = 0; i < seed.length; i += 1) {
    h = ((h * 31) + seed.charCodeAt(i)) >>> 0;
  }
  return h % 5;
}

/** 筛选本地会话列表（全部 / 私聊 / 群聊 + 可选本地关键词） */
export function filterChatsLocal(
  chats: readonly ImChatSummary[],
  filter: ImChatFilter,
  query = '',
): ImChatSummary[] {
  const kw: string = query.trim().toLowerCase();
  return chats.filter((c: ImChatSummary) => {
    if (filter === 'dm' && c.chatType !== 'dm') return false;
    if (filter === 'group' && c.chatType === 'dm') return false;
    if (!kw) return true;
    return c.title.toLowerCase().includes(kw)
      || c.subtitle.toLowerCase().includes(kw)
      || c.lastSnippet.toLowerCase().includes(kw);
  });
}
