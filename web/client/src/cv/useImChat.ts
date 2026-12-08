/**
 * 通用 im_chat 聊天客户端状态与轮询 Hook（全内存态，绝不落库、不入全局记忆）：
 * - 会话列表加载、全部/私聊/群聊筛选、10 秒带 since_rev 轻刷、分页加载；
 * - 500ms 防抖或回车触发远端搜联系人（im_contacts_search）与搜群（im_chats_search）；
 * - 点击未聊联系人调 im_open_dm 进空白私聊草稿，绝不静默发空消息；
 * - 消息流首屏拉取、上拉翻页、活跃 3 秒增量拉取（开启脏提示退让至 12 秒，dirty_rev 变化 250ms 内补拉），切走或切后台立即停定时器（0 QPS）；
 * - 群成员列表按群内存缓存 5 分钟，输 @ 零请求本地过滤；
 * - 发信/引用回复生成 cvm_ + 24 位随机十六进制 client_msg_id 并锁钮，精确呈现 SENT / NOT_SENT / UNCERTAIN 三态与 -32008 权限引导。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type {
  PluginImMention,
  PluginImSendResult,
  PluginOpPayload,
  PluginWorkbenchRpcResult,
} from '@shared/api.interface';
import { getServerDegraded } from '@client/src/api/workbench';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import type { WorkbenchAppItem } from './workbenchApps';
import {
  computeImPollIntervals,
  createClientMsgId,
  filterChatsLocal,
  IM_DIRTY_DEBOUNCE_MS,
  IM_SEARCH_DEBOUNCE_MS,
  isMemberCacheFresh,
  mergeMessages,
  parseImChatsResult,
  parseImChatsSearchResult,
  parseImContactsResult,
  parseImMembersResult,
  parseImMessagesResult,
  parseImOpenDmResult,
  parseImSendResult,
  pruneUnusedMentions,
  type ImChatFilter,
  type ImChatSummary,
  type ImContact,
  type ImMember,
  type ImMessage,
  type ImOpenDmDraft,
  type ImReplyRef,
  type ImRpcErrorInfo,
} from './imChat';

interface CachedMembers {
  members: ImMember[];
  total?: number;
  truncated: boolean;
  truncatedNotice: string;
  fetchedAt: number;
}

export interface UseImChatState {
  chats: ImChatSummary[];
  visibleChats: ImChatSummary[];
  chatsLoading: boolean;
  chatsHasMore: boolean;
  chatsError: string;
  readonlyNotice: string;
  filter: ImChatFilter;
  setFilter: (next: ImChatFilter) => void;
  searchQuery: string;
  setSearchQuery: (q: string) => void;
  triggerRemoteSearch: () => void;
  clearSearch: () => void;
  searchLoading: boolean;
  searchContacts: ImContact[];
  searchChats: ImChatSummary[];
  searchIndexNotice: string;
  selectedChatId: string;
  selectedChat: ImChatSummary | null;
  draftDm: ImOpenDmDraft | null;
  selectChat: (chatId: string, chatHint?: ImChatSummary) => void;
  openContactDm: (contact: ImContact) => Promise<void>;
  clearSelection: () => void;
  messages: ImMessage[];
  messagesLoading: boolean;
  loadingOlder: boolean;
  messagesHasMore: boolean;
  messagesError: string;
  loadOlderMessages: () => Promise<void>;
  refreshActiveChat: () => Promise<void>;
  refreshChatList: () => Promise<void>;
  members: ImMember[];
  membersTotal?: number;
  membersLoading: boolean;
  membersTruncated: boolean;
  membersTruncatedNotice: string;
  ensureMembersLoaded: (chatId: string) => Promise<void>;
  replyTo: ImReplyRef | null;
  setReplyTo: (ref: ImReplyRef | null) => void;
  replyInThread: boolean;
  setReplyInThread: (v: boolean) => void;
  sending: boolean;
  sendMessage: (text: string, mentions: readonly PluginImMention[]) => Promise<{
    outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
    keepDraft: boolean;
  }>;
  permError: ImRpcErrorInfo | null;
  dismissPermError: () => void;
  rateLimitNote: string;
  pollModeLabel: string;
  loadMoreChats: () => Promise<void>;
}

const DEFAULT_READONLY_NOTICE = '浏览与拉取消息均走只读接口，绝不改动原应用已读状态';

export function useImChat(app: WorkbenchAppItem, paneActive: boolean): UseImChatState {
  const qc = useQueryClient();
  const pluginId: string = app.pluginId;
  const entryId: string = app.entryId;
  const dirtyHintRealtime: boolean = Boolean(app.capabilities.dirty_hint_realtime);

  const [pageVisible, setPageVisible] = useState<boolean>(
    () => typeof document === 'undefined' || document.visibilityState === 'visible',
  );
  useEffect(() => {
    const onVis = (): void => setPageVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, []);

  const aliveRef = useRef<boolean>(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const [chats, setChats] = useState<ImChatSummary[]>([]);
  const [chatsLoading, setChatsLoading] = useState<boolean>(false);
  const [chatsNextCursor, setChatsNextCursor] = useState<string>('');
  const [chatsHasMore, setChatsHasMore] = useState<boolean>(false);
  const [chatsError, setChatsError] = useState<string>('');
  const [readonlyNotice, setReadonlyNotice] = useState<string>(DEFAULT_READONLY_NOTICE);
  const [filter, setFilterState] = useState<ImChatFilter>('all');

  const [searchQuery, setSearchQueryState] = useState<string>('');
  const [searchLoading, setSearchLoading] = useState<boolean>(false);
  const [searchContacts, setSearchContacts] = useState<ImContact[]>([]);
  const [searchChats, setSearchChats] = useState<ImChatSummary[]>([]);
  const [searchIndexNotice, setSearchIndexNotice] = useState<string>('');

  const [selectedChatId, setSelectedChatId] = useState<string>('');
  const [extraSelectedChat, setExtraSelectedChat] = useState<ImChatSummary | null>(null);
  const [draftDm, setDraftDm] = useState<ImOpenDmDraft | null>(null);

  const [messages, setMessages] = useState<ImMessage[]>([]);
  const [messagesLoading, setMessagesLoading] = useState<boolean>(false);
  const [loadingOlder, setLoadingOlder] = useState<boolean>(false);
  const [messagesNextCursor, setMessagesNextCursor] = useState<string>('');
  const [messagesHasMore, setMessagesHasMore] = useState<boolean>(false);
  const [messagesError, setMessagesError] = useState<string>('');

  const [members, setMembers] = useState<ImMember[]>([]);
  const [membersTotal, setMembersTotal] = useState<number | undefined>(undefined);
  const [membersLoading, setMembersLoading] = useState<boolean>(false);
  const [membersTruncated, setMembersTruncated] = useState<boolean>(false);
  const [membersTruncatedNotice, setMembersTruncatedNotice] = useState<string>('');

  const [replyTo, setReplyTo] = useState<ImReplyRef | null>(null);
  const [replyInThread, setReplyInThread] = useState<boolean>(false);
  const [sending, setSending] = useState<boolean>(false);

  const [permError, setPermError] = useState<ImRpcErrorInfo | null>(null);
  const [rateLimitNote, setRateLimitNote] = useState<string>('');

  const chatsRevRef = useRef<string>('');
  const latestMsgIdRef = useRef<string>('');
  const selectedChatIdRef = useRef<string>('');
  selectedChatIdRef.current = selectedChatId;
  const activeKeyRef = useRef<string>(app.key);
  const msgInFlightRef = useRef<boolean>(false);
  const listInFlightRef = useRef<boolean>(false);
  const searchReqSeqRef = useRef<number>(0);
  const memberCacheRef = useRef<Map<string, CachedMembers>>(new Map());
  const prevDirtyRevRef = useRef<number>(app.dirtyRev);

  const runPluginOp = useCallback(
    async (payload: PluginOpPayload, timeoutMs = 20_000): Promise<OpResult> => {
      return sendOp(
        {
          op_id: newOpId(),
          kind: 'plugin_op',
          payload: payload as unknown as Record<string, unknown>,
        },
        qc,
        undefined,
        () => !aliveRef.current,
        timeoutMs,
      );
    },
    [qc],
  );

  const handleRpcError = useCallback((err: ImRpcErrorInfo): void => {
    if (err.isPermissionOrAuth) {
      setPermError(err);
      return;
    }
    if (err.errorCode === 'rate_limited') {
      const wait: string = err.retryAfterSeconds ? `，请 ${Math.ceil(err.retryAfterSeconds)} 秒后再试` : '';
      setRateLimitNote(`${err.errorText || '请求频率受限'}${wait}`);
    }
  }, []);

  // 切换插件应用时重置全部内存态
  useEffect(() => {
    if (activeKeyRef.current === app.key) return;
    activeKeyRef.current = app.key;
    chatsRevRef.current = '';
    latestMsgIdRef.current = '';
    prevDirtyRevRef.current = app.dirtyRev;
    memberCacheRef.current.clear();
    setChats([]);
    setChatsNextCursor('');
    setChatsHasMore(false);
    setChatsError('');
    setSearchQueryState('');
    setSearchContacts([]);
    setSearchChats([]);
    setSearchIndexNotice('');
    setSelectedChatId('');
    setExtraSelectedChat(null);
    setDraftDm(null);
    setMessages([]);
    setMessagesNextCursor('');
    setMessagesHasMore(false);
    setMessagesError('');
    setMembers([]);
    setMembersTotal(undefined);
    setMembersTruncated(false);
    setMembersTruncatedNotice('');
    setReplyTo(null);
    setReplyInThread(false);
    setPermError(null);
    setRateLimitNote('');
  }, [app.key, app.dirtyRev]);

  const fetchChatList = useCallback(
    async (opts: { silent?: boolean; cursor?: string; filterOverride?: ImChatFilter } = {}): Promise<void> => {
      if (listInFlightRef.current && opts.silent) return;
      listInFlightRef.current = true;
      const keyAtCall: string = activeKeyRef.current;
      const targetFilter: ImChatFilter = opts.filterOverride ?? filter;
      if (!opts.silent) {
        setChatsLoading(true);
        setChatsError('');
      }
      const payload: PluginOpPayload = {
        action: 'im_chats',
        plugin_id: pluginId,
        entry_id: entryId,
        filter: targetFilter,
        limit: 40,
        ...(opts.cursor ? { cursor: opts.cursor } : {}),
        ...(opts.silent && !opts.cursor && chatsRevRef.current ? { since_rev: chatsRevRef.current } : {}),
      };
      const res: OpResult = await runPluginOp(payload, 15_000);
      listInFlightRef.current = false;
      if (!aliveRef.current || activeKeyRef.current !== keyAtCall) return;
      if (!opts.silent) setChatsLoading(false);
      if (res.phase !== 'done') {
        if (!opts.silent) setChatsError(res.message || '暂时拉不到会话列表，稍后再试');
        return;
      }
      const parsed = parseImChatsResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        if (!opts.silent) setChatsError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      if (parsed.readonlyNotice) setReadonlyNotice(parsed.readonlyNotice);
      if (parsed.rev) chatsRevRef.current = parsed.rev;
      if (parsed.notModified) return;
      setChatsNextCursor(parsed.nextCursor);
      setChatsHasMore(parsed.hasMore);
      if (opts.cursor) {
        setChats((prev: ImChatSummary[]) => {
          const seen = new Set<string>(prev.map((c: ImChatSummary) => c.chatId));
          return [...prev, ...parsed.chats.filter((c: ImChatSummary) => !seen.has(c.chatId))];
        });
      } else {
        setChats(parsed.chats);
      }
    },
    [entryId, filter, handleRpcError, pluginId, runPluginOp],
  );

  // 首屏自动拉取会话列表
  useEffect(() => {
    if (!paneActive) return;
    void fetchChatList({ silent: false });
  }, [paneActive, app.key, filter, fetchChatList]);

  const fetchMessages = useCallback(
    async (chatId: string, mode: 'replace' | 'prepend' | 'append', cursor = ''): Promise<void> => {
      if (!chatId) return;
      if (mode === 'append' && msgInFlightRef.current) return;
      msgInFlightRef.current = true;
      const keyAtCall: string = activeKeyRef.current;
      if (mode === 'replace') {
        setMessagesLoading(true);
        setMessagesError('');
      } else if (mode === 'prepend') {
        setLoadingOlder(true);
      }
      const payload: PluginOpPayload = {
        action: 'im_messages',
        plugin_id: pluginId,
        entry_id: entryId,
        chat_id: chatId,
        limit: 30,
        ...(mode === 'prepend' && cursor ? { cursor } : {}),
        ...(mode === 'append' && latestMsgIdRef.current ? { after_msg_id: latestMsgIdRef.current } : {}),
      };
      const res: OpResult = await runPluginOp(payload, 20_000);
      msgInFlightRef.current = false;
      if (!aliveRef.current || activeKeyRef.current !== keyAtCall || selectedChatIdRef.current !== chatId) return;
      if (mode === 'replace') setMessagesLoading(false);
      if (mode === 'prepend') setLoadingOlder(false);
      if (res.phase !== 'done') {
        if (mode === 'replace') setMessagesError(res.message || '消息流拉取失败，请重试');
        return;
      }
      const parsed = parseImMessagesResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        if (mode === 'replace') setMessagesError(parsed.error.errorText);
        return;
      }
      setRateLimitNote('');
      if (parsed.latestMsgId && mode !== 'prepend') {
        latestMsgIdRef.current = parsed.latestMsgId;
      }
      if (mode !== 'append') {
        setMessagesNextCursor(parsed.nextCursor);
        setMessagesHasMore(parsed.hasMore);
      }
      setMessages((prev: ImMessage[]) => mergeMessages(prev, parsed.messages, mode));
    },
    [entryId, handleRpcError, pluginId, runPluginOp],
  );

  // 选中会话变化时拉取首屏消息流
  useEffect(() => {
    if (!selectedChatId) {
      latestMsgIdRef.current = '';
      setMessages([]);
      setMessagesNextCursor('');
      setMessagesHasMore(false);
      setMessagesError('');
      return;
    }
    latestMsgIdRef.current = '';
    setMessages([]);
    setMessagesNextCursor('');
    setMessagesHasMore(false);
    setReplyTo(null);
    setReplyInThread(false);
    void fetchMessages(selectedChatId, 'replace');
  }, [selectedChatId, fetchMessages]);

  const selectChat = useCallback((chatId: string, chatHint?: ImChatSummary): void => {
    setDraftDm(null);
    setSelectedChatId(chatId);
    if (chatHint) setExtraSelectedChat(chatHint);
    // 仅清除当前浏览器内存的本地脏圆点，绝不向服务端或原应用标已读
    setChats((prev: ImChatSummary[]) =>
      prev.map((c: ImChatSummary) => (c.chatId === chatId && c.dirty ? { ...c, dirty: false } : c)),
    );
  }, []);

  const clearSelection = useCallback((): void => {
    setSelectedChatId('');
    setExtraSelectedChat(null);
    setDraftDm(null);
    setReplyTo(null);
    setReplyInThread(false);
  }, []);

  const openContactDm = useCallback(
    async (contact: ImContact): Promise<void> => {
      if (contact.existingChatId) {
        const hint: ImChatSummary = {
          chatId: contact.existingChatId,
          chatType: 'dm',
          title: contact.name,
          subtitle: contact.subtitle,
          avatarFallback: contact.avatarFallback,
          peerId: contact.contactId,
          peerKind: contact.kind,
          muted: false,
          external: contact.isExternal,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: '',
          lastTs: '',
          dirty: false,
          openUrl: null,
        };
        selectChat(contact.existingChatId, hint);
        return;
      }
      // 未聊过联系人：调 im_open_dm 纯解析，绝不静默发空消息
      setReplyTo(null);
      setReplyInThread(false);
      const res: OpResult = await runPluginOp(
        {
          action: 'im_open_dm',
          plugin_id: pluginId,
          entry_id: entryId,
          contact_id: contact.contactId,
        },
        10_000,
      );
      if (!aliveRef.current) return;
      if (res.phase !== 'done') {
        // 即使解析暂失败也允许先进入本地私聊草稿态（不自动发消息）
        setSelectedChatId('');
        setExtraSelectedChat(null);
        setDraftDm({
          chatId: '',
          draftTarget: { kind: 'contact', contact_id: contact.contactId },
          title: contact.name,
          subtitle: contact.subtitle,
          hasHistory: false,
          openUrl: null,
        });
        return;
      }
      const parsed = parseImOpenDmResult(res.data as PluginWorkbenchRpcResult | undefined, contact);
      if (parsed.error) {
        handleRpcError(parsed.error);
        return;
      }
      if (!parsed.draft) return;
      if (parsed.draft.chatId && parsed.draft.hasHistory) {
        selectChat(parsed.draft.chatId, {
          chatId: parsed.draft.chatId,
          chatType: 'dm',
          title: parsed.draft.title,
          subtitle: parsed.draft.subtitle,
          avatarFallback: contact.avatarFallback,
          peerId: contact.contactId,
          peerKind: contact.kind,
          muted: false,
          external: contact.isExternal,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: '',
          lastTs: '',
          dirty: false,
          openUrl: parsed.draft.openUrl,
        });
        return;
      }
      setSelectedChatId('');
      setExtraSelectedChat(null);
      setDraftDm(parsed.draft);
    },
    [entryId, handleRpcError, pluginId, runPluginOp, selectChat],
  );

  const executeRemoteSearch = useCallback(
    async (rawQuery: string): Promise<void> => {
      const q: string = rawQuery.trim();
      if (!q) {
        setSearchLoading(false);
        setSearchContacts([]);
        setSearchChats([]);
        setSearchIndexNotice('');
        return;
      }
      const seq: number = searchReqSeqRef.current + 1;
      searchReqSeqRef.current = seq;
      setSearchLoading(true);
      const canContacts: boolean = app.capabilities.search_contacts !== false;
      const canChats: boolean = app.capabilities.search_chats !== false;
      const [cRes, gRes] = await Promise.all([
        canContacts
          ? runPluginOp(
              {
                action: 'im_contacts_search',
                plugin_id: pluginId,
                entry_id: entryId,
                query: q,
                include_bots: true,
                limit: 20,
              },
              15_000,
            )
          : Promise.resolve<OpResult | null>(null),
        canChats
          ? runPluginOp(
              {
                action: 'im_chats_search',
                plugin_id: pluginId,
                entry_id: entryId,
                query: q,
                limit: 20,
              },
              15_000,
            )
          : Promise.resolve<OpResult | null>(null),
      ]);
      if (!aliveRef.current || searchReqSeqRef.current !== seq) return;
      setSearchLoading(false);
      const notices: string[] = [];
      if (cRes && cRes.phase === 'done') {
        const parsedC = parseImContactsResult(cRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedC.error) handleRpcError(parsedC.error);
        else {
          setSearchContacts(parsedC.contacts);
          if (parsedC.indexDelayNotice) notices.push(parsedC.indexDelayNotice);
        }
      }
      if (gRes && gRes.phase === 'done') {
        const parsedG = parseImChatsSearchResult(gRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedG.error) handleRpcError(parsedG.error);
        else {
          setSearchChats(parsedG.chats);
          if (parsedG.indexDelayNotice) notices.push(parsedG.indexDelayNotice);
        }
      }
      setSearchIndexNotice(notices[0] || '远端群搜索索引可能存在约 1 分钟延迟');
    },
    [app.capabilities.search_chats, app.capabilities.search_contacts, entryId, handleRpcError, pluginId, runPluginOp],
  );

  // 搜索输入 500ms 防抖
  useEffect(() => {
    const q: string = searchQuery.trim();
    if (!q) {
      searchReqSeqRef.current += 1;
      setSearchLoading(false);
      setSearchContacts([]);
      setSearchChats([]);
      setSearchIndexNotice('');
      return undefined;
    }
    const timer: number = window.setTimeout(() => {
      void executeRemoteSearch(q);
    }, IM_SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [searchQuery, executeRemoteSearch]);

  const triggerRemoteSearch = useCallback((): void => {
    if (searchQuery.trim()) void executeRemoteSearch(searchQuery);
  }, [executeRemoteSearch, searchQuery]);

  const clearSearch = useCallback((): void => {
    setSearchQueryState('');
  }, []);

  const ensureMembersLoaded = useCallback(
    async (chatId: string): Promise<void> => {
      if (!chatId) return;
      const cached: CachedMembers | undefined = memberCacheRef.current.get(chatId);
      if (cached && isMemberCacheFresh(cached.fetchedAt)) {
        setMembers(cached.members);
        setMembersTotal(cached.total);
        setMembersTruncated(cached.truncated);
        setMembersTruncatedNotice(cached.truncatedNotice);
        return;
      }
      setMembersLoading(true);
      const res: OpResult = await runPluginOp(
        {
          action: 'im_members',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          limit: 100,
        },
        15_000,
      );
      if (!aliveRef.current || selectedChatIdRef.current !== chatId) return;
      setMembersLoading(false);
      if (res.phase !== 'done') return;
      const parsed = parseImMembersResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        handleRpcError(parsed.error);
        return;
      }
      const entry: CachedMembers = {
        members: parsed.members,
        total: parsed.total,
        truncated: parsed.truncated,
        truncatedNotice: parsed.truncatedNotice,
        fetchedAt: Date.now(),
      };
      memberCacheRef.current.set(chatId, entry);
      setMembers(entry.members);
      setMembersTotal(entry.total);
      setMembersTruncated(entry.truncated);
      setMembersTruncatedNotice(entry.truncatedNotice);
    },
    [entryId, handleRpcError, pluginId, runPluginOp],
  );

  // 活跃轮询节流：仅停留且页面可见时运行；切走或切后台立即停定时器（0 QPS）
  const pollIntervals = useMemo(
    () =>
      computeImPollIntervals({
        active: paneActive,
        visible: pageVisible,
        hasSelectedChat: Boolean(selectedChatId),
        dirtyHintRealtime,
        degraded: getServerDegraded(),
      }),
    [dirtyHintRealtime, pageVisible, paneActive, selectedChatId],
  );

  useEffect(() => {
    if (!pollIntervals.msgMs || !selectedChatId) return undefined;
    const id: number = window.setInterval(() => {
      void fetchMessages(selectedChatId, 'append');
    }, pollIntervals.msgMs);
    return () => window.clearInterval(id);
  }, [fetchMessages, pollIntervals.msgMs, selectedChatId]);

  useEffect(() => {
    if (!pollIntervals.listMs) return undefined;
    const id: number = window.setInterval(() => {
      void fetchChatList({ silent: true });
    }, pollIntervals.listMs);
    return () => window.clearInterval(id);
  }, [fetchChatList, pollIntervals.listMs]);

  // 收到 plugin:index.dirty_rev 变化时在 300ms 内快速补拉（250ms 防抖）
  useEffect(() => {
    if (app.dirtyRev <= 0 || app.dirtyRev === prevDirtyRevRef.current) return undefined;
    prevDirtyRevRef.current = app.dirtyRev;
    if (!paneActive || !pageVisible) return undefined;
    const id: number = window.setTimeout(() => {
      if (selectedChatIdRef.current) {
        void fetchMessages(selectedChatIdRef.current, 'append');
      }
      void fetchChatList({ silent: true });
    }, IM_DIRTY_DEBOUNCE_MS);
    return () => window.clearTimeout(id);
  }, [app.dirtyRev, fetchChatList, fetchMessages, pageVisible, paneActive]);

  const sendMessage = useCallback(
    async (rawText: string, rawMentions: readonly PluginImMention[]): Promise<{
      outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
      keepDraft: boolean;
    }> => {
      const text: string = rawText.trim();
      if (!text || sending) return { outcome: 'NOT_SENT', keepDraft: true };
      const targetChatId: string = selectedChatId || draftDm?.chatId || '';
      const draftTarget = !targetChatId ? draftDm?.draftTarget : undefined;
      if (!targetChatId && !draftTarget) return { outcome: 'NOT_SENT', keepDraft: true };

      const clientMsgId: string = createClientMsgId();
      const mentions: PluginImMention[] = pruneUnusedMentions(text, rawMentions);
      const optimisticId = `local_${clientMsgId}`;
      const optimistic: ImMessage = {
        msgId: optimisticId,
        sender: { id: 'self', name: '我', kind: 'user', isSelf: true },
        msgType: 'text',
        text,
        mentions,
        ...(replyTo ? { replyTo } : {}),
        threadId: '',
        attachments: [],
        createdAt: Math.floor(Date.now() / 1000),
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发送中…',
      };

      setSending(true);
      setMessages((prev: ImMessage[]) => [...prev, optimistic]);

      const payload: PluginOpPayload =
        replyTo && targetChatId
          ? {
              action: 'im_reply',
              plugin_id: pluginId,
              entry_id: entryId,
              client_msg_id: clientMsgId,
              chat_id: targetChatId,
              reply_to_msg_id: replyTo.msgId,
              in_thread: replyInThread,
              text,
              ...(mentions.length ? { mentions } : {}),
            }
          : {
              action: 'im_send',
              plugin_id: pluginId,
              entry_id: entryId,
              client_msg_id: clientMsgId,
              ...(targetChatId ? { chat_id: targetChatId } : {}),
              ...(draftTarget ? { target: draftTarget } : {}),
              text,
              ...(mentions.length ? { mentions } : {}),
            };

      const res: OpResult = await runPluginOp(payload, 20_000);
      if (!aliveRef.current) return { outcome: 'UNCERTAIN', keepDraft: false };
      setSending(false);

      const parsed = parseImSendResult(
        res.data as PluginImSendResult | undefined,
        res.phase,
        res.message,
      );

      if (parsed.outcome === 'SENT') {
        const finalId: string = parsed.msgId || optimisticId;
        if (parsed.msgId) latestMsgIdRef.current = parsed.msgId;
        const shortKey: string = clientMsgId.slice(0, 10);
        const note: string = parsed.replayed ? `✓ 已发出（幂等重放 · ${shortKey}）` : `✓ 已发出 · ${shortKey}`;
        setMessages((prev: ImMessage[]) =>
          prev.map((m: ImMessage) =>
            m.msgId === optimisticId
              ? {
                  ...m,
                  msgId: finalId,
                  createdAt: parsed.createdAt || m.createdAt,
                  localStatus: 'sent',
                  replayed: parsed.replayed,
                  statusNote: note,
                }
              : m,
          ),
        );
        setReplyTo(null);
        setReplyInThread(false);
        // 新建私聊发出首条后平滑切入正式会话
        if (!targetChatId && parsed.chatId && draftDm) {
          const createdChat: ImChatSummary = {
            chatId: parsed.chatId,
            chatType: 'dm',
            title: draftDm.title,
            subtitle: draftDm.subtitle,
            avatarFallback: draftDm.title ? Array.from(draftDm.title)[0] ?? '?' : '?',
            peerId: draftDm.draftTarget?.contact_id ?? '',
            peerKind: 'user',
            muted: false,
            external: false,
            unreadHint: 'none',
            unreadCount: 0,
            lastSnippet: text,
            lastTs: Math.floor(Date.now() / 1000),
            dirty: false,
            openUrl: draftDm.openUrl,
          };
          setDraftDm(null);
          setExtraSelectedChat(createdChat);
          setSelectedChatId(parsed.chatId);
          setChats((prev: ImChatSummary[]) => [createdChat, ...prev.filter((c: ImChatSummary) => c.chatId !== parsed.chatId)]);
        }
        void fetchChatList({ silent: true });
        return { outcome: 'SENT', keepDraft: false };
      }

      if (parsed.error) handleRpcError(parsed.error);

      if (parsed.outcome === 'NOT_SENT') {
        setMessages((prev: ImMessage[]) =>
          prev.map((m: ImMessage) =>
            m.msgId === optimisticId
              ? {
                  ...m,
                  localStatus: 'not_sent',
                  retryable: parsed.retryable,
                  statusNote: `未发出：${parsed.error?.errorText || '请求被拒绝'}`,
                }
              : m,
          ),
        );
        return { outcome: 'NOT_SENT', keepDraft: true };
      }

      // UNCERTAIN：严禁自动重发，清空草稿避免误双击重复发送
      setMessages((prev: ImMessage[]) =>
        prev.map((m: ImMessage) =>
          m.msgId === optimisticId
            ? {
                ...m,
                localStatus: 'uncertain',
                retryable: false,
                statusNote: parsed.error?.errorText || '发送状态不确定，请勿盲目重发，建议先刷新核实',
              }
            : m,
        ),
      );
      setReplyTo(null);
      setReplyInThread(false);
      return { outcome: 'UNCERTAIN', keepDraft: false };
    },
    [draftDm, entryId, fetchChatList, handleRpcError, pluginId, replyInThread, replyTo, runPluginOp, selectedChatId, sending],
  );

  const selectedChat: ImChatSummary | null = useMemo(() => {
    if (!selectedChatId) return null;
    return chats.find((c: ImChatSummary) => c.chatId === selectedChatId)
      ?? (extraSelectedChat?.chatId === selectedChatId ? extraSelectedChat : null);
  }, [chats, extraSelectedChat, selectedChatId]);

  const visibleChats: ImChatSummary[] = useMemo(
    () => filterChatsLocal(chats, filter, searchQuery),
    [chats, filter, searchQuery],
  );

  const loadOlderMessages = useCallback(async (): Promise<void> => {
    if (!selectedChatId || !messagesNextCursor || loadingOlder) return;
    await fetchMessages(selectedChatId, 'prepend', messagesNextCursor);
  }, [fetchMessages, loadingOlder, messagesNextCursor, selectedChatId]);

  const refreshActiveChat = useCallback(async (): Promise<void> => {
    if (!selectedChatId) return;
    await fetchMessages(selectedChatId, 'replace');
  }, [fetchMessages, selectedChatId]);

  const refreshChatList = useCallback(async (): Promise<void> => {
    chatsRevRef.current = '';
    await fetchChatList({ silent: false });
  }, [fetchChatList]);

  const loadMoreChats = useCallback(async (): Promise<void> => {
    if (!chatsNextCursor || chatsLoading) return;
    await fetchChatList({ silent: false, cursor: chatsNextCursor });
  }, [chatsLoading, chatsNextCursor, fetchChatList]);

  const pollModeLabel: string = !pollIntervals.msgMs
    ? '已暂停刷新'
    : dirtyHintRealtime
      ? '脏提示加速 · 12 秒静默刷新'
      : '活跃 3 秒轻刷新';

  return {
    chats,
    visibleChats,
    chatsLoading,
    chatsHasMore,
    chatsError,
    readonlyNotice,
    filter,
    setFilter: (next: ImChatFilter) => {
      chatsRevRef.current = '';
      setFilterState(next);
    },
    searchQuery,
    setSearchQuery: setSearchQueryState,
    triggerRemoteSearch,
    clearSearch,
    searchLoading,
    searchContacts,
    searchChats,
    searchIndexNotice,
    selectedChatId,
    selectedChat,
    draftDm,
    selectChat,
    openContactDm,
    clearSelection,
    messages,
    messagesLoading,
    loadingOlder,
    messagesHasMore,
    messagesError,
    loadOlderMessages,
    refreshActiveChat,
    refreshChatList,
    members,
    membersTotal,
    membersLoading,
    membersTruncated,
    membersTruncatedNotice,
    ensureMembersLoaded,
    replyTo,
    setReplyTo,
    replyInThread,
    setReplyInThread,
    sending,
    sendMessage,
    permError,
    dismissPermError: () => setPermError(null),
    rateLimitNote,
    pollModeLabel,
    loadMoreChats,
  };
}
