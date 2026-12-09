/**
 * 通用 im_chat 聊天客户端状态与轮询 Hook：
 * - 会话列表加载、全部/未读/@我/私聊/群聊筛选、带 since_rev 轻刷与分页加载，辅以按 (account_id, appKey) 隔离的轻量 IndexedDB 热缓存；
 * - 活跃期挂载 /api/plugins/dirty?wait=15 长轮询压低收新消息延迟，内存吃紧或旧服务端自动回退 10 秒轮询，切走或后台立即 0 QPS；
 * - 置顶会话、文件夹行；头像按批经 im_avatars 换成网页图片，换不到的画首字；
 * - 0 ms 本地快照与缓存正文秒搜，180 ms 防抖后单次 im_search 聚合检索人/群与聊天记录（旧插件或旧 Bridge 自动回落双接口）；
 * - 点击未聊联系人调 im_open_dm 进空白私聊草稿，绝不静默发空消息；
 * - 群成员列表按群内存缓存 5 分钟，输 @ 零请求本地过滤；
 * - 发信/引用回复按气泡队列化支持连发（不锁输入框），回执携带 message/chat_summary 时原地认领免发后补拉，严守 SENT/NOT_SENT/UNCERTAIN 三态。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type {
  PluginImMention,
  PluginImSendResult,
  PluginOpPayload,
  PluginWorkbenchRpcResult,
  SayFile,
} from '@shared/api.interface';
import { downloadUploadFile, fetchPluginsDirty, getServerDegraded } from '@client/src/api/workbench';
import { PLUGINS_INDEX_KEY } from '@client/src/hooks/use-plugins';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import type { WorkbenchAppItem } from './workbenchApps';
import {
  applySentChatSummary,
  clearImChatCache,
  computeImPollIntervals,
  createClientMsgId,
  filterChatsLocal,
  hydrateImListFromIdb,
  hydrateImThreadFromIdb,
  IM_DIRTY_DEBOUNCE_MS,
  IM_SEARCH_DEBOUNCE_MS,
  imAttachmentSummaryText,
  imCacheScope,
  imChatMemory,
  imListView,
  mediaKey,
  isMemberCacheFresh,
  mergeMessages,
  mergeRefresh,
  parseImAvatarsResult,
  parseImChatsResult,
  parseImChatsSearchResult,
  parseImContactsResult,
  parseImMediaFileResult,
  parseImMediaResult,
  parseImMembersResult,
  parseImMessagesResult,
  parseImOpenDmResult,
  parseImSearchResult,
  parseImSendResult,
  persistImListToIdb,
  persistImThreadToIdb,
  pruneUnusedMentions,
  searchLocalCachedMessages,
  searchLocalSnapshot,
  type ImAttachment,
  type ImChatFilter,
  type ImChatSummary,
  type ImContact,
  type ImFolder,
  type ImMediaImage,
  type ImMember,
  type ImMessage,
  type ImOpenDmDraft,
  type ImReplyRef,
  type ImRpcErrorInfo,
  type ImSearchMessageHit,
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
  /** 列表里的文件夹行（只在“全部”里出现），各自记着排在哪个会话后面 */
  folders: ImFolder[];
  /** 置顶的会话（按置顶顺序） */
  pinned: ImChatSummary[];
  /** 置顶总数（插件给 pinned_total 时以它为准，未给按 pinned.length） */
  pinnedTotal: number;
  /** 正在看哪个文件夹里面；null 是在主列表 */
  openFolder: ImFolder | null;
  enterFolder: (folder: ImFolder) => void;
  leaveFolder: () => void;
  /** 头像 key 换到的网页图片编号；还没换到或换不到时 undefined，画首字 */
  avatarImageId: (avatarKey: string) => string | undefined;
  chatsLoading: boolean;
  chatsHasMore: boolean;
  chatsError: string;
  filter: ImChatFilter;
  setFilter: (next: ImChatFilter) => void;
  searchQuery: string;
  setSearchQuery: (q: string) => void;
  triggerRemoteSearch: () => void;
  clearSearch: () => void;
  searchLoading: boolean;
  /** 0 ms 本地优先命中的会话（横跨主列表、置顶与已缓存视图） */
  localSearchChats: ImChatSummary[];
  searchContacts: ImContact[];
  searchChats: ImChatSummary[];
  /** 消息正文搜索命中片段（0 ms 本地缓存线程 + 远端 im_search 合并去重） */
  searchMessages: ImSearchMessageHit[];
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
  sendingCount: number;
  sendMessage: (text: string, mentions: readonly PluginImMention[], files?: readonly SayFile[]) => Promise<{
    outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
    keepDraft: boolean;
  }>;
  retryFailedMessage: (msgId: string) => Promise<void>;
  dismissLocalMessage: (msgId: string) => void;
  permError: ImRpcErrorInfo | null;
  dismissPermError: () => void;
  rateLimitNote: string;
  loadMoreChats: () => Promise<void>;
  /** 换一张聊天图片的网页图片编号；拿不到时给一句原因 */
  fetchMedia: (chatId: string, msgId: string, att: ImAttachment) => Promise<{ image?: ImMediaImage; reason?: string }>;
  /** 下载聊天里的普通文件（走 im_media kind='file' + /api/uploads/:id/download） */
  downloadMediaFile: (chatId: string, msgId: string, att: { resourceKey?: string; name?: string }) => Promise<{ ok: boolean; reason?: string }>;
}

/** 同时最多几张聊天图片在取：Bridge 那边图片单走一条道，多了也是排队 */
const MEDIA_CONCURRENCY = 2;
/** 一批最多换几个头像（和 Bridge 的 IM_AVATAR_KEYS_MAX 一致），攒多久发一批 */
const AVATAR_BATCH = 20;
const AVATAR_GATHER_MS = 120;
const DIRTY_LONG_POLL_WAIT_S = 15;
const DIRTY_FALLBACK_RETRY_MS = 10_000;
const DIRTY_NEXT_TICK_MS = 150;

export function useImChat(app: WorkbenchAppItem, paneActive: boolean): UseImChatState {
  const qc = useQueryClient();
  const pluginId: string = app.pluginId;
  const entryId: string = app.entryId;
  const authAccount: string = app.authAccount || '';
  const cacheScope: string = imCacheScope(authAccount, app.key);
  const dirtyHintRealtime: boolean = Boolean(app.capabilities.dirty_hint_realtime);
  const canAvatars: boolean = Boolean(app.capabilities.avatars);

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

  const [chats, setChats] = useState<ImChatSummary[]>(() => imChatMemory.list(cacheScope, 'all')?.chats ?? []);
  const [chatsLoading, setChatsLoading] = useState<boolean>(false);
  const [chatsNextCursor, setChatsNextCursor] = useState<string>(() => imChatMemory.list(cacheScope, 'all')?.nextCursor ?? '');
  const [chatsHasMore, setChatsHasMore] = useState<boolean>(() => imChatMemory.list(cacheScope, 'all')?.hasMore ?? false);
  const [chatsError, setChatsError] = useState<string>('');
  const [filter, setFilterState] = useState<ImChatFilter>('all');
  const [folders, setFolders] = useState<ImFolder[]>(() => imChatMemory.list(cacheScope, 'all')?.folders ?? []);
  const [pinned, setPinned] = useState<ImChatSummary[]>(() => imChatMemory.list(cacheScope, 'all')?.pinned ?? []);
  const [pinnedTotal, setPinnedTotal] = useState<number>(() => imChatMemory.list(cacheScope, 'all')?.pinnedTotal ?? 0);
  const [openFolder, setOpenFolder] = useState<ImFolder | null>(null);
  const [avatarRev, setAvatarRev] = useState<number>(0);

  const [searchQuery, setSearchQueryState] = useState<string>('');
  const [searchLoading, setSearchLoading] = useState<boolean>(false);
  const [searchRemoteQuery, setSearchRemoteQuery] = useState<string>('');
  const [searchContacts, setSearchContacts] = useState<ImContact[]>([]);
  const [searchChats, setSearchChats] = useState<ImChatSummary[]>([]);
  const [searchRemoteMessages, setSearchRemoteMessages] = useState<ImSearchMessageHit[]>([]);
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
  const [sendingCount, setSendingCount] = useState<number>(0);
  const [dirtyLongPollOk, setDirtyLongPollOk] = useState<boolean>(false);

  const [permError, setPermError] = useState<ImRpcErrorInfo | null>(null);
  const [rateLimitNote, setRateLimitNote] = useState<string>('');

  const chatsRevRef = useRef<string>(imChatMemory.list(cacheScope, 'all')?.rev ?? '');
  const latestMsgIdRef = useRef<string>('');
  // `messages` 现在属于哪个会话：只在它和选中会话一致时写回内存缓存
  const threadChatRef = useRef<string>('');
  const selectedChatIdRef = useRef<string>('');
  selectedChatIdRef.current = selectedChatId;
  const activeScopeRef = useRef<string>(cacheScope);
  const msgInFlightRef = useRef<boolean>(false);
  const listInFlightRef = useRef<boolean>(false);
  // 用户点出来的查询还没回来的条数：后台轮询见到就跳过这一拍，不和点击抢插件
  const userOpsRef = useRef<number>(0);
  const mediaSlotsRef = useRef<{ running: number; waiting: Array<() => void> }>({ running: 0, waiting: [] });
  const mediaInflightRef = useRef<Map<string, Promise<{ image?: ImMediaImage; reason?: string }>>>(new Map());
  const searchReqSeqRef = useRef<number>(0);
  const searchFallbackRef = useRef<boolean>(false);
  const memberCacheRef = useRef<Map<string, CachedMembers>>(new Map());
  const prevDirtyRevRef = useRef<number>(app.dirtyRev);
  const dirtyUnsupportedRef = useRef<boolean>(false);
  const sendQueuesRef = useRef<Map<string, Promise<void>>>(new Map());
  const resolvedDraftChatsRef = useRef<Map<string, string>>(new Map());
  const idbPersistTimerRef = useRef<number | null>(null);
  const avatarQueueRef = useRef<{ waiting: Set<string>; missed: Set<string>; timer: number | null; running: boolean; off: boolean }>({
    waiting: new Set(),
    missed: new Set(),
    timer: null,
    running: false,
    off: false,
  });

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

  const runUserOp = useCallback(
    async (payload: PluginOpPayload, timeoutMs = 20_000): Promise<OpResult> => {
      userOpsRef.current += 1;
      try {
        return await runPluginOp(payload, timeoutMs);
      } finally {
        userOpsRef.current -= 1;
      }
    },
    [runPluginOp],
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

  // 插件退出登录时立即清空本地内存与 IndexedDB 缓存
  useEffect(() => {
    if (app.authState === 'signed_out') {
      void clearImChatCache({ pluginId });
    }
  }, [app.authState, pluginId]);

  // 切换插件应用或插件登录账号时重置全部内存态
  useEffect(() => {
    if (activeScopeRef.current === cacheScope) return;
    activeScopeRef.current = cacheScope;
    chatsRevRef.current = '';
    latestMsgIdRef.current = '';
    threadChatRef.current = '';
    prevDirtyRevRef.current = app.dirtyRev;
    searchFallbackRef.current = false;
    sendQueuesRef.current.clear();
    resolvedDraftChatsRef.current.clear();
    memberCacheRef.current.clear();
    setChats([]);
    setFolders([]);
    setPinned([]);
    setPinnedTotal(0);
    setOpenFolder(null);
    avatarQueueRef.current.waiting.clear();
    avatarQueueRef.current.missed.clear();
    avatarQueueRef.current.off = false;
    setChatsNextCursor('');
    setChatsHasMore(false);
    setChatsError('');
    setSearchQueryState('');
    setSearchRemoteQuery('');
    setSearchContacts([]);
    setSearchChats([]);
    setSearchRemoteMessages([]);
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
    setSendingCount(0);
    setPermError(null);
    setRateLimitNote('');
  }, [cacheScope, app.dirtyRev]);

  // 列表现在看的是哪个视图：一种筛选，或者某个文件夹里面；回包回来时视图已经换了就不要
  const listView: string = imListView(filter, openFolder?.folderId ?? '');
  const viewRef = useRef<string>(listView);
  viewRef.current = listView;

  const fetchChatList = useCallback(
    async (opts: { silent?: boolean; cursor?: string; filterOverride?: ImChatFilter } = {}): Promise<void> => {
      if (opts.silent && listInFlightRef.current) return;
      if (opts.silent) listInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
      const targetFilter: ImChatFilter = opts.filterOverride ?? filter;
      const folderId: string = openFolder?.folderId ?? '';
      const view: string = imListView(targetFilter, folderId);
      if (!opts.silent) {
        setChatsLoading(true);
        setChatsError('');
      }
      const cachedList = imChatMemory.list(scopeAtCall, view);
      const payload: PluginOpPayload = {
        action: 'im_chats',
        plugin_id: pluginId,
        entry_id: entryId,
        filter: folderId ? 'all' : targetFilter,
        limit: 40,
        ...(folderId ? { folder: folderId } : {}),
        ...(opts.cursor ? { cursor: opts.cursor } : {}),
        ...(opts.silent && !opts.cursor && chatsRevRef.current ? { since_rev: chatsRevRef.current } : {}),
      };
      const res: OpResult = opts.silent ? await runPluginOp(payload, 15_000) : await runUserOp(payload, 15_000);
      if (opts.silent) listInFlightRef.current = false;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || viewRef.current !== view) return;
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
      if (parsed.rev) chatsRevRef.current = parsed.rev;
      if (parsed.notModified) return;
      setChatsNextCursor(parsed.nextCursor);
      setChatsHasMore(parsed.hasMore);
      const nextChats: ImChatSummary[] = opts.cursor
        ? [
            ...(cachedList?.chats ?? []),
            ...parsed.chats.filter((c: ImChatSummary) => !cachedList?.chats.some((p: ImChatSummary) => p.chatId === c.chatId)),
          ]
        : parsed.chats;
      // 文件夹和置顶跟着首页走；翻页只追加会话，不动它们
      const nextFolders: ImFolder[] = opts.cursor ? [...(cachedList?.folders ?? []), ...parsed.folders] : parsed.folders;
      const nextPinned: ImChatSummary[] = opts.cursor || parsed.pinned === null ? (cachedList?.pinned ?? []) : parsed.pinned;
      const nextPinnedTotal: number =
        opts.cursor
          ? (cachedList?.pinnedTotal ?? nextPinned.length)
          : (parsed.pinnedTotal ?? (parsed.pinned !== null ? parsed.pinned.length : (cachedList?.pinnedTotal ?? nextPinned.length)));
      const nextCache = {
        chats: nextChats,
        folders: nextFolders,
        pinned: nextPinned,
        pinnedTotal: nextPinnedTotal,
        nextCursor: parsed.nextCursor,
        hasMore: parsed.hasMore,
        rev: parsed.rev,
      };
      imChatMemory.putList(scopeAtCall, view, nextCache);
      if (!opts.cursor && view === 'all') {
        void persistImListToIdb(authAccount, app.key, view, nextCache);
      }
      setChats(nextChats);
      setFolders(nextFolders);
      setPinned(nextPinned);
      setPinnedTotal(nextPinnedTotal);
    },
    [app.key, authAccount, entryId, filter, handleRpcError, openFolder, pluginId, runPluginOp, runUserOp],
  );

  // 首屏自动拉取会话列表：优先内存热缓存，未命中则异步水合 IndexedDB 后后台静默刷新
  useEffect(() => {
    if (!paneActive) return;
    const scopeAtCall = cacheScope;
    const cachedList = imChatMemory.list(scopeAtCall, listView);
    if (cachedList) {
      setChats(cachedList.chats);
      setFolders(cachedList.folders);
      setPinned(cachedList.pinned);
      setPinnedTotal(cachedList.pinnedTotal ?? cachedList.pinned.length);
      setChatsNextCursor(cachedList.nextCursor);
      setChatsHasMore(cachedList.hasMore);
      chatsRevRef.current = cachedList.rev;
      void fetchChatList({ silent: true });
      return;
    }
    chatsRevRef.current = '';
    if (listView === 'all') {
      void hydrateImListFromIdb(authAccount, app.key, listView).then((idbList) => {
        if (!idbList || !aliveRef.current || activeScopeRef.current !== scopeAtCall || viewRef.current !== listView) return;
        if (imChatMemory.list(scopeAtCall, listView)) return;
        imChatMemory.putList(scopeAtCall, listView, idbList);
        setChats(idbList.chats);
        setFolders(idbList.folders);
        setPinned(idbList.pinned);
        setPinnedTotal(idbList.pinnedTotal ?? idbList.pinned.length);
        setChatsNextCursor(idbList.nextCursor);
        setChatsHasMore(idbList.hasMore);
        setChatsLoading(false);
        chatsRevRef.current = idbList.rev;
      });
    }
    void fetchChatList({ silent: false });
  }, [paneActive, app.key, authAccount, cacheScope, listView, fetchChatList]);

  const enterFolder = useCallback((folder: ImFolder): void => {
    setOpenFolder(folder);
    setChats(imChatMemory.list(activeScopeRef.current, imListView('all', folder.folderId))?.chats ?? []);
    setFolders([]);
    setChatsNextCursor('');
    setChatsHasMore(false);
  }, []);

  const leaveFolder = useCallback((): void => setOpenFolder(null), []);

  // 头像：把列表、置顶、文件夹、消息、搜索结果里还没换到的头像 key 攒一小会儿，按批换成网页图片
  const flushAvatars = useCallback(async (): Promise<void> => {
    const q = avatarQueueRef.current;
    q.timer = null;
    if (q.running || q.off || !q.waiting.size) return;
    const scopeAtCall: string = activeScopeRef.current;
    const batch: string[] = Array.from(q.waiting).slice(0, AVATAR_BATCH);
    batch.forEach((k: string) => q.waiting.delete(k));
    q.running = true;
    try {
      const res: OpResult = await runPluginOp({ action: 'im_avatars', plugin_id: pluginId, entry_id: entryId, keys: batch }, 40_000);
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) return;
      if (res.phase !== 'done') {
        batch.forEach((k: string) => q.missed.add(k));
        return;
      }
      const parsed = parseImAvatarsResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported') q.off = true;
        batch.forEach((k: string) => q.missed.add(k));
        return;
      }
      parsed.avatars.forEach((id: string, key: string) => imChatMemory.putAvatar(scopeAtCall, key, id));
      batch.filter((k: string) => !parsed.avatars.has(k)).forEach((k: string) => q.missed.add(k));
      if (parsed.avatars.size) setAvatarRev((n: number) => n + 1);
    } finally {
      q.running = false;
      if (q.waiting.size && !q.off) q.timer = window.setTimeout(() => void flushAvatars(), AVATAR_GATHER_MS);
    }
  }, [entryId, pluginId, runPluginOp]);

  const fetchMessages = useCallback(
    async (chatId: string, mode: 'replace' | 'refresh' | 'prepend' | 'append', cursor = ''): Promise<void> => {
      if (!chatId) return;
      if (mode === 'append' && msgInFlightRef.current) return;
      msgInFlightRef.current = true;
      const scopeAtCall: string = activeScopeRef.current;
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
      const res: OpResult = mode === 'append' ? await runPluginOp(payload, 20_000) : await runUserOp(payload, 20_000);
      msgInFlightRef.current = false;
      if (!aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== chatId) return;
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
      if (mode === 'refresh') {
        // 后台拉到的最新一页和缓存合并；和缓存接上了就保留已经翻过的更早历史和它的翻页位置
        const cached = imChatMemory.thread(scopeAtCall, chatId);
        const merged = mergeRefresh(cached?.messages ?? [], parsed.messages);
        if (!merged.keptOlder || !cached) {
          setMessagesNextCursor(parsed.nextCursor);
          setMessagesHasMore(parsed.hasMore);
        }
        setMessages((prev: ImMessage[]) => mergeRefresh(prev, parsed.messages).messages);
        return;
      }
      if (mode !== 'append') {
        setMessagesNextCursor(parsed.nextCursor);
        setMessagesHasMore(parsed.hasMore);
      }
      setMessages((prev: ImMessage[]) => mergeMessages(prev, parsed.messages, mode));
    },
    [entryId, handleRpcError, pluginId, runPluginOp, runUserOp],
  );

  // 选中会话变化时：优先内存缓存，未命中时异步水合 IndexedDB 后后台拉最新一页合并
  useEffect(() => {
    threadChatRef.current = selectedChatId;
    setMessagesError('');
    if (!selectedChatId) {
      latestMsgIdRef.current = '';
      setMessages([]);
      setMessagesNextCursor('');
      setMessagesHasMore(false);
      return;
    }
    setReplyTo(null);
    setReplyInThread(false);
    const scopeAtCall = activeScopeRef.current;
    const cached = imChatMemory.thread(scopeAtCall, selectedChatId);
    if (cached) {
      latestMsgIdRef.current = cached.latestMsgId;
      setMessages(cached.messages);
      setMessagesNextCursor(cached.nextCursor);
      setMessagesHasMore(cached.hasMore);
      void fetchMessages(selectedChatId, 'refresh');
      return;
    }
    latestMsgIdRef.current = '';
    setMessages([]);
    setMessagesNextCursor('');
    setMessagesHasMore(false);
    const targetChat = selectedChatId;
    void hydrateImThreadFromIdb(authAccount, app.key, targetChat).then((idbThread) => {
      if (!idbThread || !aliveRef.current || activeScopeRef.current !== scopeAtCall || selectedChatIdRef.current !== targetChat) return;
      if (imChatMemory.thread(scopeAtCall, targetChat)) return;
      imChatMemory.putThread(scopeAtCall, targetChat, idbThread);
      latestMsgIdRef.current = idbThread.latestMsgId;
      setMessages((prev) => (prev.length ? prev : idbThread.messages));
      setMessagesNextCursor((prev) => prev || idbThread.nextCursor);
      setMessagesHasMore((prev) => prev || idbThread.hasMore);
      setMessagesLoading(false);
    });
    void fetchMessages(selectedChatId, 'replace');
  }, [app.key, authAccount, selectedChatId, fetchMessages]);

  // 当前会话的消息写回内存缓存与轻量 IndexedDB 热缓存（只在 messages 确实属于选中会话时写）
  useEffect(() => {
    const chatId: string = selectedChatIdRef.current;
    if (!chatId || threadChatRef.current !== chatId) return;
    const scopeAtCall = activeScopeRef.current;
    if (!messages.length && !imChatMemory.thread(scopeAtCall, chatId)) return;
    const entry = {
      messages,
      nextCursor: messagesNextCursor,
      hasMore: messagesHasMore,
      latestMsgId: latestMsgIdRef.current,
    };
    imChatMemory.putThread(scopeAtCall, chatId, entry);
    if (messages.some((m) => !m.localStatus)) {
      if (idbPersistTimerRef.current !== null) window.clearTimeout(idbPersistTimerRef.current);
      idbPersistTimerRef.current = window.setTimeout(() => {
        idbPersistTimerRef.current = null;
        void persistImThreadToIdb(authAccount, app.key, chatId, entry);
      }, 300);
    }
  }, [app.key, authAccount, messages, messagesHasMore, messagesNextCursor]);

  useEffect(() => {
    if (!canAvatars || !paneActive) return;
    const q = avatarQueueRef.current;
    if (q.off) return;
    const keys: string[] = [
      ...pinned.map((c: ImChatSummary) => c.avatarKey),
      ...chats.map((c: ImChatSummary) => c.avatarKey),
      ...folders.map((f: ImFolder) => f.avatarKey),
      ...searchContacts.map((c: ImContact) => c.avatarKey),
      ...searchChats.map((c: ImChatSummary) => c.avatarKey),
      ...searchRemoteMessages.map((m: ImSearchMessageHit) => m.chatAvatarKey),
      ...messages.map((m: ImMessage) => m.sender.avatarKey),
    ];
    for (const key of keys) {
      if (!key || q.missed.has(key) || imChatMemory.avatar(cacheScope, key)) continue;
      q.waiting.add(key);
    }
    if (q.waiting.size && q.timer === null && !q.running) {
      q.timer = window.setTimeout(() => void flushAvatars(), AVATAR_GATHER_MS);
    }
  }, [cacheScope, canAvatars, chats, flushAvatars, folders, messages, paneActive, pinned, searchChats, searchContacts, searchRemoteMessages]);

  useEffect(() => () => {
    const q = avatarQueueRef.current;
    if (q.timer !== null) window.clearTimeout(q.timer);
    q.timer = null;
    if (idbPersistTimerRef.current !== null) window.clearTimeout(idbPersistTimerRef.current);
    idbPersistTimerRef.current = null;
  }, []);

  // avatarRev 变了（换到新头像）就换一个新函数，让用到头像的地方重画
  const avatarImageId = useMemo(
    () => (avatarKey: string): string | undefined => (avatarRev >= 0 && avatarKey ? imChatMemory.avatar(cacheScope, avatarKey) : undefined),
    [cacheScope, avatarRev],
  );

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
          avatarKey: contact.avatarKey,
          mention: 'none',
          lastSenderName: '',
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
      // 未聊过联系人：先进空白私聊草稿让页面立刻有反应，再调 im_open_dm 纯解析，绝不静默发空消息
      setReplyTo(null);
      setReplyInThread(false);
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
      const res: OpResult = await runUserOp(
        {
          action: 'im_open_dm',
          plugin_id: pluginId,
          entry_id: entryId,
          contact_id: contact.contactId,
        },
        10_000,
      );
      if (!aliveRef.current) return;
      // 解析失败就停在刚才的本地私聊草稿（不自动发消息）
      if (res.phase !== 'done') return;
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
          avatarKey: contact.avatarKey,
          mention: 'none',
          lastSenderName: '',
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
    [entryId, handleRpcError, pluginId, runUserOp, selectChat],
  );

  const executeLegacyDualSearch = useCallback(
    async (q: string, seq: number): Promise<void> => {
      const canContacts: boolean = app.capabilities.search_contacts !== false;
      const canChats: boolean = app.capabilities.search_chats !== false;
      const [cRes, gRes] = await Promise.all([
        canContacts
          ? runUserOp(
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
          ? runUserOp(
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
      setSearchRemoteQuery(q);
      const notices: string[] = [];
      let nextContacts: ImContact[] = [];
      let nextChats: ImChatSummary[] = [];
      if (cRes && cRes.phase === 'done') {
        const parsedC = parseImContactsResult(cRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedC.error) handleRpcError(parsedC.error);
        else {
          nextContacts = parsedC.contacts;
          if (parsedC.indexDelayNotice) notices.push(parsedC.indexDelayNotice);
        }
      }
      if (gRes && gRes.phase === 'done') {
        const parsedG = parseImChatsSearchResult(gRes.data as PluginWorkbenchRpcResult | undefined);
        if (parsedG.error) handleRpcError(parsedG.error);
        else {
          nextChats = parsedG.chats;
          if (parsedG.indexDelayNotice) notices.push(parsedG.indexDelayNotice);
        }
      }
      setSearchContacts(nextContacts);
      setSearchChats(nextChats);
      setSearchRemoteMessages([]);
      setSearchIndexNotice(notices[0] || '');
    },
    [app.capabilities.search_chats, app.capabilities.search_contacts, entryId, handleRpcError, pluginId, runUserOp],
  );

  const executeRemoteSearch = useCallback(
    async (rawQuery: string): Promise<void> => {
      const q: string = rawQuery.trim();
      if (!q) {
        setSearchLoading(false);
        setSearchContacts([]);
        setSearchChats([]);
        setSearchRemoteMessages([]);
        setSearchIndexNotice('');
        return;
      }
      const seq: number = searchReqSeqRef.current + 1;
      searchReqSeqRef.current = seq;
      setSearchLoading(true);
      if (searchFallbackRef.current) {
        await executeLegacyDualSearch(q, seq);
        return;
      }
      const res: OpResult = await runUserOp(
        {
          action: 'im_search',
          plugin_id: pluginId,
          entry_id: entryId,
          query: q,
          limit: 20,
          include_bots: true,
          include_remote: true,
        },
        15_000,
      );
      if (!aliveRef.current || searchReqSeqRef.current !== seq) return;
      if (res.phase === 'failed') {
        const msg = (res.message || '').toLowerCase();
        if (msg.includes('不合法') || msg.includes('unsupported') || msg.includes('not found') || msg.includes('im_search')) {
          searchFallbackRef.current = true;
          await executeLegacyDualSearch(q, seq);
          return;
        }
        setSearchLoading(false);
        setSearchRemoteQuery(q);
        return;
      }
      if (res.phase !== 'done') {
        setSearchLoading(false);
        setSearchRemoteQuery(q);
        return;
      }
      const parsed = parseImSearchResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (parsed.error) {
        if (parsed.error.errorCode === 'unsupported' || parsed.error.errorCode === 'method_not_found') {
          searchFallbackRef.current = true;
          await executeLegacyDualSearch(q, seq);
          return;
        }
        setSearchLoading(false);
        setSearchRemoteQuery(q);
        handleRpcError(parsed.error);
        return;
      }
      setSearchLoading(false);
      setSearchRemoteQuery(q);
      setSearchContacts(parsed.contacts);
      setSearchChats(parsed.chats);
      setSearchRemoteMessages(parsed.messages);
      setSearchIndexNotice(parsed.indexDelayNotice);
    },
    [entryId, executeLegacyDualSearch, handleRpcError, pluginId, runUserOp],
  );

  // 搜索输入 180ms 防抖：输入非空词立刻进 loading 态，防抖窗口内绝不闪现假空态
  useEffect(() => {
    const q: string = searchQuery.trim();
    if (!q) {
      searchReqSeqRef.current += 1;
      setSearchLoading(false);
      setSearchRemoteQuery('');
      setSearchContacts([]);
      setSearchChats([]);
      setSearchRemoteMessages([]);
      setSearchIndexNotice('');
      return undefined;
    }
    const canRemote: boolean = app.capabilities.search_contacts !== false || app.capabilities.search_chats !== false;
    if (canRemote) setSearchLoading(true);
    const timer: number = window.setTimeout(() => {
      void executeRemoteSearch(q);
    }, IM_SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [app.capabilities.search_chats, app.capabilities.search_contacts, searchQuery, executeRemoteSearch]);

  const triggerRemoteSearch = useCallback((): void => {
    if (searchQuery.trim()) void executeRemoteSearch(searchQuery);
  }, [executeRemoteSearch, searchQuery]);

  const clearSearch = useCallback((): void => {
    setSearchQueryState('');
  }, []);

  const localSearchChats: ImChatSummary[] = useMemo(() => {
    const q: string = searchQuery.trim();
    if (!q) return [];
    const allList = imChatMemory.list(cacheScope, 'all');
    return searchLocalSnapshot(q, {
      chats,
      pinned,
      extra: allList?.chats,
    });
  }, [cacheScope, chats, pinned, searchQuery]);

  const localSearchMessages: ImSearchMessageHit[] = useMemo(() => {
    const q: string = searchQuery.trim();
    if (!q) return [];
    const allList = imChatMemory.list(cacheScope, 'all');
    return searchLocalCachedMessages(q, cacheScope, [...pinned, ...chats, ...(allList?.chats ?? [])]);
  }, [cacheScope, chats, pinned, searchQuery]);

  // 仅当在线检索结果对应当前关键词时展示，避免切换关键词瞬间闪旧词结果
  const currentSearchContacts: ImContact[] = useMemo(
    () => (searchRemoteQuery === searchQuery.trim() ? searchContacts : []),
    [searchContacts, searchQuery, searchRemoteQuery],
  );
  const currentSearchChats: ImChatSummary[] = useMemo(
    () => (searchRemoteQuery === searchQuery.trim() ? searchChats : []),
    [searchChats, searchQuery, searchRemoteQuery],
  );
  const currentSearchMessages: ImSearchMessageHit[] = useMemo(() => {
    const remote = searchRemoteQuery === searchQuery.trim() ? searchRemoteMessages : [];
    if (!remote.length) return localSearchMessages;
    const seen = new Set<string>(remote.map((m) => `${m.chatId}\n${m.msgId}`));
    return [...remote, ...localSearchMessages.filter((m) => !seen.has(`${m.chatId}\n${m.msgId}`))];
  }, [localSearchMessages, searchQuery, searchRemoteMessages, searchRemoteQuery]);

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
      const res: OpResult = await runUserOp(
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
    [entryId, handleRpcError, pluginId, runUserOp],
  );

  // 活跃轮询节流：仅停留且页面可见时运行；切走或切后台立即停定时器（0 QPS）
  const pollIntervals = useMemo(
    () =>
      computeImPollIntervals({
        active: paneActive,
        visible: pageVisible,
        hasSelectedChat: Boolean(selectedChatId),
        dirtyHintRealtime: dirtyHintRealtime || dirtyLongPollOk,
        degraded: getServerDegraded(),
      }),
    [dirtyHintRealtime, dirtyLongPollOk, pageVisible, paneActive, selectedChatId],
  );

  // 活跃期挂载 GET /api/plugins/dirty?wait=15 长轮询压低收新消息延迟，内存吃紧或旧服务端自动回退 10 秒轮询
  useEffect(() => {
    if (!paneActive || !pageVisible || dirtyUnsupportedRef.current) {
      setDirtyLongPollOk(false);
      return undefined;
    }
    let cancelled = false;
    let ctrl: AbortController | null = null;
    let sleepTimer: number | null = null;
    const waitMs = (ms: number): Promise<void> =>
      new Promise<void>((resolve) => {
        sleepTimer = window.setTimeout(() => {
          sleepTimer = null;
          resolve();
        }, ms);
      });
    const loop = async (): Promise<void> => {
      let since = '';
      while (!cancelled && aliveRef.current) {
        ctrl = new AbortController();
        try {
          const res = await fetchPluginsDirty(since, DIRTY_LONG_POLL_WAIT_S, ctrl.signal);
          if (cancelled || !aliveRef.current) return;
          if (!res) {
            setDirtyLongPollOk(false);
            await waitMs(DIRTY_FALLBACK_RETRY_MS);
            continue;
          }
          const hadSince = Boolean(since);
          since = res.rev;
          const entryRev = res.dirty_revs[app.key] ?? 0;
          if (entryRev > 0 && entryRev > prevDirtyRevRef.current) {
            prevDirtyRevRef.current = entryRev;
            if (selectedChatIdRef.current) {
              void fetchMessages(selectedChatIdRef.current, 'append');
            }
            void fetchChatList({ silent: true });
            void qc.invalidateQueries({ queryKey: PLUGINS_INDEX_KEY });
          }
          if (res.degraded || (hadSince && !res.waited && !res.changed)) {
            setDirtyLongPollOk(false);
            await waitMs(DIRTY_FALLBACK_RETRY_MS);
          } else {
            setDirtyLongPollOk(true);
            await waitMs(DIRTY_NEXT_TICK_MS);
          }
        } catch (err: unknown) {
          if (cancelled || !aliveRef.current) return;
          const status = (err as { response?: { status?: number } })?.response?.status;
          if (status === 404) {
            dirtyUnsupportedRef.current = true;
            setDirtyLongPollOk(false);
            return;
          }
          setDirtyLongPollOk(false);
          await waitMs(DIRTY_FALLBACK_RETRY_MS);
        }
      }
    };
    void loop();
    return () => {
      cancelled = true;
      ctrl?.abort();
      if (sleepTimer !== null) window.clearTimeout(sleepTimer);
    };
  }, [app.key, fetchChatList, fetchMessages, pageVisible, paneActive, qc]);

  useEffect(() => {
    if (!pollIntervals.msgMs || !selectedChatId) return undefined;
    const id: number = window.setInterval(() => {
      if (userOpsRef.current > 0) return;
      void fetchMessages(selectedChatId, 'append');
    }, pollIntervals.msgMs);
    return () => window.clearInterval(id);
  }, [fetchMessages, pollIntervals.msgMs, selectedChatId]);

  useEffect(() => {
    if (!pollIntervals.listMs) return undefined;
    const id: number = window.setInterval(() => {
      if (userOpsRef.current > 0) return;
      void fetchChatList({ silent: true });
    }, pollIntervals.listMs);
    return () => window.clearInterval(id);
  }, [fetchChatList, pollIntervals.listMs]);

  // 收到 plugin:index.dirty_rev 变化时在 250ms 内快速补拉（作为长轮询降级时的兜底）
  useEffect(() => {
    if (app.dirtyRev <= 0 || app.dirtyRev <= prevDirtyRevRef.current) return undefined;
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

  const enqueueSend = useCallback(
    (
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
      replyOverride?: { replyTo: ImReplyRef | null; replyInThread: boolean },
    ): Promise<{
      outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN';
      keepDraft: boolean;
    }> => {
      const text: string = rawText.trim();
      const sendFiles: SayFile[] = Array.isArray(rawFiles) ? rawFiles.filter(Boolean) : [];
      if (!text && !sendFiles.length) return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });
      const initialChatId: string = selectedChatId || draftDm?.chatId || '';
      const draftContactId: string = !initialChatId ? (draftDm?.draftTarget?.contact_id ?? '') : '';
      const draftTarget = !initialChatId ? draftDm?.draftTarget : undefined;
      if (!initialChatId && !draftTarget) return Promise.resolve({ outcome: 'NOT_SENT', keepDraft: true });

      const activeReply: ImReplyRef | null = replyOverride ? replyOverride.replyTo : replyTo;
      const activeReplyInThread: boolean = replyOverride ? replyOverride.replyInThread : replyInThread;
      const draftSnapshot: ImOpenDmDraft | null = draftDm;
      const scopeAtCall: string = activeScopeRef.current;
      const clientMsgId: string = createClientMsgId();
      const mentions: PluginImMention[] = pruneUnusedMentions(text, rawMentions);
      const optimisticId = `local_${clientMsgId}`;
      const optimisticAtts: ImAttachment[] = sendFiles.map((f: SayFile) => ({
        kind: f.mime.startsWith('image/') ? 'image' : 'file',
        name: f.name,
        sizeBytes: f.size,
        mime: f.mime,
        summary: f.mime.startsWith('image/') ? '[图片]' : f.name,
      }));
      const optimistic: ImMessage = {
        msgId: optimisticId,
        sender: { id: 'self', name: '我', kind: 'user', isSelf: true, avatarKey: '' },
        msgType: sendFiles.length && !text ? (optimisticAtts.every((a) => a.kind === 'image') ? 'image' : 'file') : 'text',
        text,
        mentions,
        ...(activeReply ? { replyTo: activeReply } : {}),
        threadId: '',
        attachments: optimisticAtts,
        ...(sendFiles.length ? { localFiles: [...sendFiles] } : {}),
        createdAt: Math.floor(Date.now() / 1000),
        deleted: false,
        openUrl: null,
        localStatus: 'sending',
        clientMsgId,
        statusNote: '发送中',
      };

      setSendingCount((n: number) => n + 1);
      setMessages((prev: ImMessage[]) => [...prev, optimistic]);
      if (!replyOverride) {
        setReplyTo(null);
        setReplyInThread(false);
      }

      const updateBubble = (targetChat: string, updater: (m: ImMessage) => ImMessage): void => {
        if (activeScopeRef.current === scopeAtCall && (selectedChatIdRef.current === targetChat || (!targetChat && !selectedChatIdRef.current))) {
          setMessages((prev: ImMessage[]) => prev.map((m: ImMessage) => (m.msgId === optimisticId ? updater(m) : m)));
        }
        if (targetChat) {
          const cached = imChatMemory.thread(scopeAtCall, targetChat);
          if (cached && cached.messages.some((m) => m.msgId === optimisticId)) {
            imChatMemory.putThread(scopeAtCall, targetChat, {
              ...cached,
              messages: cached.messages.map((m) => (m.msgId === optimisticId ? updater(m) : m)),
            });
          }
        }
      };

      const queueKey = initialChatId || `draft:${draftContactId}`;
      const prevTask: Promise<void> = sendQueuesRef.current.get(queueKey) ?? Promise.resolve();
      let resolveOutcome!: (v: { outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }) => void;
      const resultPromise = new Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }>((resolve) => {
        resolveOutcome = resolve;
      });

      const runOne = prevTask.catch(() => undefined).then(async () => {
        try {
          const resolvedChatId = initialChatId || (draftContactId ? resolvedDraftChatsRef.current.get(draftContactId) ?? '' : '');
          const payload: PluginOpPayload =
            activeReply && resolvedChatId
              ? {
                  action: 'im_reply',
                  plugin_id: pluginId,
                  entry_id: entryId,
                  client_msg_id: clientMsgId,
                  chat_id: resolvedChatId,
                  reply_to_msg_id: activeReply.msgId,
                  in_thread: activeReplyInThread,
                  text,
                  ...(mentions.length ? { mentions } : {}),
                  ...(sendFiles.length ? { files: sendFiles } : {}),
                }
              : {
                  action: 'im_send',
                  plugin_id: pluginId,
                  entry_id: entryId,
                  client_msg_id: clientMsgId,
                  ...(resolvedChatId ? { chat_id: resolvedChatId } : {}),
                  ...(!resolvedChatId && draftTarget ? { target: draftTarget } : {}),
                  text,
                  ...(mentions.length ? { mentions } : {}),
                  ...(sendFiles.length ? { files: sendFiles } : {}),
                };

          const res: OpResult = await runPluginOp(payload, sendFiles.length ? 95_000 : 20_000);
          if (!aliveRef.current || activeScopeRef.current !== scopeAtCall) {
            resolveOutcome({ outcome: 'UNCERTAIN', keepDraft: false });
            return;
          }

          const parsed = parseImSendResult(
            res.data as PluginImSendResult | undefined,
            res.phase,
            res.message,
          );

          if (parsed.outcome === 'SENT') {
            const effectiveChatId = resolvedChatId || parsed.chatId;
            if (!resolvedChatId && parsed.chatId && draftContactId) {
              resolvedDraftChatsRef.current.set(draftContactId, parsed.chatId);
            }
            const finalId: string = parsed.msgId || optimisticId;
            const lastReturnedId: string = parsed.msgIds?.length ? parsed.msgIds[parsed.msgIds.length - 1] : parsed.msgId;
            if (lastReturnedId && selectedChatIdRef.current === effectiveChatId) {
              latestMsgIdRef.current = lastReturnedId;
            }
            const note: string =
              parsed.failedCount && parsed.failedCount > 0
                ? `已发出 ${parsed.sentCount ?? 1} 项，${parsed.failedCount} 项未发出`
                : '已发出';

            updateBubble(resolvedChatId, (m: ImMessage) => {
              if (parsed.message) {
                return {
                  ...parsed.message,
                  msgId: parsed.message.msgId || finalId,
                  sender: { ...parsed.message.sender, isSelf: true },
                  createdAt: parsed.message.createdAt || parsed.createdAt || m.createdAt,
                  localStatus: 'sent',
                  clientMsgId,
                  replayed: parsed.replayed,
                  statusNote: note,
                };
              }
              return {
                ...m,
                msgId: finalId,
                createdAt: parsed.createdAt || m.createdAt,
                localStatus: 'sent',
                replayed: parsed.replayed,
                statusNote: note,
              };
            });

            // 新建私聊发出首条后平滑切入正式会话
            if (!resolvedChatId && parsed.chatId && draftSnapshot) {
              const createdChat: ImChatSummary = parsed.chatSummary ?? {
                chatId: parsed.chatId,
                chatType: 'dm',
                title: draftSnapshot.title,
                subtitle: draftSnapshot.subtitle,
                avatarFallback: draftSnapshot.title ? Array.from(draftSnapshot.title)[0] ?? '?' : '?',
                avatarKey: '',
                mention: 'none',
                lastSenderName: '',
                peerId: draftSnapshot.draftTarget?.contact_id ?? '',
                peerKind: 'user',
                muted: false,
                external: false,
                unreadHint: 'none',
                unreadCount: 0,
                lastSnippet: text || imAttachmentSummaryText(sendFiles),
                lastTs: Math.floor(Date.now() / 1000),
                dirty: false,
                openUrl: draftSnapshot.openUrl,
              };
              setDraftDm(null);
              setExtraSelectedChat(createdChat);
              setSelectedChatId(parsed.chatId);
              setChats((prev: ImChatSummary[]) => applySentChatSummary(prev, createdChat));
            } else if (parsed.chatSummary) {
              const summary = parsed.chatSummary;
              setChats((prev: ImChatSummary[]) => {
                const next = applySentChatSummary(prev, summary);
                const cached = imChatMemory.list(scopeAtCall, viewRef.current);
                if (cached) {
                  const updatedCache = { ...cached, chats: next };
                  imChatMemory.putList(scopeAtCall, viewRef.current, updatedCache);
                  if (viewRef.current === 'all') void persistImListToIdb(authAccount, app.key, 'all', updatedCache);
                }
                return next;
              });
            } else {
              void fetchChatList({ silent: true });
            }

            // 回执已携带完整标准化消息时原地认领完毕，不再补拉整页消息；老插件未带 message 且含附件时回落补拉
            if (!parsed.message && sendFiles.length && effectiveChatId) {
              void fetchMessages(effectiveChatId, 'refresh');
            }
            resolveOutcome({ outcome: 'SENT', keepDraft: false });
            return;
          }

          if (parsed.error) handleRpcError(parsed.error);

          if (parsed.outcome === 'NOT_SENT') {
            updateBubble(resolvedChatId, (m: ImMessage) => ({
              ...m,
              localStatus: 'not_sent',
              retryable: parsed.retryable,
              statusNote: `未发出：${parsed.error?.errorText || '请求被拒绝'}`,
            }));
            resolveOutcome({ outcome: 'NOT_SENT', keepDraft: false });
            return;
          }

          // UNCERTAIN：严禁自动重发，保持气泡核对入口
          updateBubble(resolvedChatId, (m: ImMessage) => ({
            ...m,
            localStatus: 'uncertain',
            retryable: false,
            statusNote: parsed.error?.errorText || '不确定发出去没有，等几秒看消息有没有出现，别急着重发',
          }));
          resolveOutcome({ outcome: 'UNCERTAIN', keepDraft: false });
        } finally {
          if (aliveRef.current) {
            setSendingCount((n: number) => Math.max(0, n - 1));
          }
          if (sendQueuesRef.current.get(queueKey) === runOne) {
            sendQueuesRef.current.delete(queueKey);
          }
        }
      });

      sendQueuesRef.current.set(queueKey, runOne);
      return resultPromise;
    },
    [app.key, authAccount, draftDm, entryId, fetchChatList, fetchMessages, handleRpcError, pluginId, replyInThread, replyTo, runPluginOp, selectedChatId],
  );

  const sendMessage = useCallback(
    (
      rawText: string,
      rawMentions: readonly PluginImMention[],
      rawFiles?: readonly SayFile[],
    ): Promise<{ outcome: 'SENT' | 'NOT_SENT' | 'UNCERTAIN'; keepDraft: boolean }> =>
      enqueueSend(rawText, rawMentions, rawFiles),
    [enqueueSend],
  );

  const dismissLocalMessage = useCallback((msgId: string): void => {
    setMessages((prev: ImMessage[]) => prev.filter((m: ImMessage) => !(m.msgId === msgId && m.localStatus)));
  }, []);

  const retryFailedMessage = useCallback(
    async (msgId: string): Promise<void> => {
      const target = messages.find((m: ImMessage) => m.msgId === msgId && m.localStatus === 'not_sent');
      if (!target) return;
      setMessages((prev: ImMessage[]) => prev.filter((m: ImMessage) => m.msgId !== msgId));
      await enqueueSend(target.text, target.mentions, target.localFiles, {
        replyTo: target.replyTo ?? null,
        replyInThread: false,
      });
    },
    [enqueueSend, messages],
  );

  const downloadMediaFile = useCallback(
    async (
      chatId: string,
      msgId: string,
      att: { resourceKey?: string; name?: string },
    ): Promise<{ ok: boolean; reason?: string }> => {
      if (!att.resourceKey) return { ok: false, reason: '缺少文件标识，请到原应用查看' };
      const res: OpResult = await runUserOp(
        {
          action: 'im_media',
          plugin_id: pluginId,
          entry_id: entryId,
          chat_id: chatId,
          msg_id: msgId,
          resource_key: att.resourceKey,
          kind: 'file',
        },
        65_000,
      );
      if (res.phase !== 'done') return { ok: false, reason: res.message || '文件下载失败' };
      const parsed = parseImMediaFileResult(res.data as PluginWorkbenchRpcResult | undefined);
      if (!parsed.file) {
        if (parsed.error) handleRpcError(parsed.error);
        return { ok: false, reason: parsed.error?.errorText || '文件下载失败' };
      }
      try {
        const blob: Blob = await downloadUploadFile(parsed.file.fileId);
        const url: string = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = parsed.file.name || att.name || 'download';
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
        return { ok: true };
      } catch {
        return { ok: false, reason: '浏览器拉取文件失败，请重试' };
      }
    },
    [entryId, handleRpcError, pluginId, runUserOp],
  );

  const fetchMedia = useCallback(
    (chatId: string, msgId: string, att: ImAttachment): Promise<{ image?: ImMediaImage; reason?: string }> => {
      const key: string = mediaKey(cacheScope, chatId, msgId, att.resourceKey ?? '');
      const hit: ImMediaImage | undefined = imChatMemory.image(key);
      if (hit) return Promise.resolve({ image: hit });
      const going = mediaInflightRef.current.get(key);
      if (going) return going;
      const slots = mediaSlotsRef.current;
      const take = (): Promise<void> => {
        if (slots.running < MEDIA_CONCURRENCY) {
          slots.running += 1;
          return Promise.resolve();
        }
        return new Promise<void>((resolve) => slots.waiting.push(resolve));
      };
      const release = (): void => {
        const next = slots.waiting.shift();
        if (next) next();
        else slots.running -= 1;
      };
      const task = (async (): Promise<{ image?: ImMediaImage; reason?: string }> => {
        await take();
        try {
          for (let attempt = 0; attempt < 2; attempt += 1) {
            const res: OpResult = await runPluginOp(
              {
                action: 'im_media',
                plugin_id: pluginId,
                entry_id: entryId,
                chat_id: chatId,
                msg_id: msgId,
                resource_key: att.resourceKey ?? '',
                kind: att.kind === 'sticker' ? 'sticker' : 'image',
              },
              40_000,
            );
            if (res.phase !== 'done') return { reason: res.message || '图片没取到' };
            const parsed = parseImMediaResult(res.data as PluginWorkbenchRpcResult | undefined);
            if (parsed.image) {
              imChatMemory.putImage(key, parsed.image);
              return { image: parsed.image };
            }
            const wait: number = parsed.error?.retryAfterSeconds ?? 0;
            if (attempt > 0 || parsed.error?.errorCode !== 'rate_limited' || wait <= 0) {
              return { reason: parsed.error?.errorText || '图片没取到' };
            }
            await new Promise<void>((resolve) => window.setTimeout(resolve, Math.min(wait, 10) * 1000));
          }
          return { reason: '图片没取到' };
        } finally {
          release();
          mediaInflightRef.current.delete(key);
        }
      })();
      mediaInflightRef.current.set(key, task);
      return task;
    },
    [cacheScope, entryId, pluginId, runPluginOp],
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

  return {
    chats,
    visibleChats,
    folders,
    pinned,
    pinnedTotal,
    openFolder,
    enterFolder,
    leaveFolder,
    avatarImageId,
    chatsLoading,
    chatsHasMore,
    chatsError,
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
    localSearchChats,
    searchContacts: currentSearchContacts,
    searchChats: currentSearchChats,
    searchMessages: currentSearchMessages,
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
    sending: sendingCount > 0,
    sendingCount,
    sendMessage,
    retryFailedMessage,
    dismissLocalMessage,
    permError,
    dismissPermError: () => setPermError(null),
    rateLimitNote,
    loadMoreChats,
    fetchMedia,
    downloadMediaFile,
  };
}
