/**
 * 通用 im_chat 工作台聊天客户端（零平台硬编码、全内存态、遵守 tokens.css 与 12 条手机红线）：
 * - 桌面端双栏融合（292px 会话/搜索栏 + 消息流与输入卡），分屏窄格与手机端自动切单栏钻取全屏（无底栏）；
 * - 支持全部/私聊/群聊筛选、脏圆点、只读浏览不标已读轻标识；
 * - 搜联系人（区分已聊/未聊，点未聊走 im_open_dm 进空白草稿绝不发空消息）与搜群（500ms 防抖/回车 + 索引延迟轻提示）；
 * - 消息流支持上拉翻页、引用块、图片缩略图（插件声明 media_read 时经 im_media 换成网页图片，点开放大）与附件卡、@ 高亮、
 *   以及「引用回复」「转给管家」「开新话题」（仅预填草稿不自动发）；
 * - 输入框向上浮出 @ 群成员选择器（5 分钟缓存、大群截断提示、↑↓ Enter、附带结构化 mentions[]）；
 * - 四层幂等三态发信（发送中 / ✓ 已发出 / 发送状态不确定请勿盲目重发）与 -32008 缺权限/登录引导横幅。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  AtSign,
  Check,
  CornerUpLeft,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  MessageSquarePlus,
  Paperclip,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Users,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { PluginImMention } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { shortWhen } from './format';
import { withQuote } from './progressData';
import { SentImages } from './TurnImages';
import type { WorkbenchAppItem } from './workbenchApps';
import {
  applyMentionPick,
  avatarToneIndex,
  detectAtTrigger,
  filterMembersLocal,
  formatAttachmentSize,
  formatDuration,
  formatImMessageDraft,
  isAttachmentPlaceholder,
  splitMentionSegments,
  type ImAttachment,
  type ImChatFilter,
  type ImChatSummary,
  type ImContact,
  type ImMediaImage,
  type ImMember,
  type ImMessage,
} from './imChat';
import { useImChat } from './useImChat';
import './imChat.css';

const NEW_TOPIC_DRAFT_KEY = '__new_topic__';

const FILTER_TABS: readonly { key: ImChatFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'dm', label: '私聊' },
  { key: 'group', label: '群聊' },
];

function formatImClock(ts: number | string): string {
  if (typeof ts === 'number' && ts > 0) {
    return shortWhen(ts > 1e12 ? Math.floor(ts / 1000) : ts);
  }
  if (typeof ts === 'string' && ts.trim()) {
    const parsed: number = Date.parse(ts);
    if (Number.isFinite(parsed)) return shortWhen(Math.floor(parsed / 1000));
    return ts.trim();
  }
  return '';
}

const ATTACHMENT_WORDS: Readonly<Record<string, string>> = {
  image: '图片',
  sticker: '表情',
  file: '文件',
  audio: '语音',
  media: '视频',
  video: '视频',
  folder: '文件夹',
  merge_forward: '聊天记录',
  interactive: '卡片消息',
};

const isImageKind = (att: ImAttachment): boolean => att.kind === 'image' || att.kind === 'sticker';

/** 附件卡：名字写真名，只有“[图片]”这类占位时写种类；下面一行写大小、时长，或者“在原应用里看” */
const AttachmentCard: React.FC<{ att: ImAttachment; note?: string }> = ({ att, note }) => {
  const word: string = ATTACHMENT_WORDS[att.kind] ?? '附件';
  const rawName: string = att.name || att.summary;
  const name: string = !rawName || /^\[[^\]]*\]$/u.test(rawName.trim()) ? word : rawName;
  const meta: string = note || [formatAttachmentSize(att.sizeBytes), formatDuration(att.durationSec)].filter(Boolean).join(' · ') || '在原应用里看';
  return (
    <div className="im-att-card" data-testid="im-att-card">
      <span className="im-att-ico" aria-hidden="true">
        {isImageKind(att) ? <ImageIcon /> : att.kind === 'file' ? <FileText /> : <Paperclip />}
      </span>
      <div className="im-att-info">
        <div className="im-att-name">{name}</div>
        <div className="im-att-sub">{meta}</div>
      </div>
    </div>
  );
};

/** 聊天里的一张图：滚到眼前才去换网页图片编号，拿到后画缩略图、点开放大；拿不到就退回附件卡写一句原因，点一下再试 */
const ChatImage: React.FC<{
  att: ImAttachment;
  chatId: string;
  msgId: string;
  fetchMedia: (chatId: string, msgId: string, att: ImAttachment) => Promise<{ image?: ImMediaImage; reason?: string }>;
}> = ({ att, chatId, msgId, fetchMedia }) => {
  // 父页每次轮询都会重渲染、附件对象也会换新：取图只跟“哪张图”和“再试一次”走
  const latest = useRef({ att, fetchMedia });
  latest.current = { att, fetchMedia };
  const resourceKey: string = att.resourceKey ?? '';
  const boxRef = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState<boolean>(false);
  const [image, setImage] = useState<ImMediaImage | null>(null);
  const [reason, setReason] = useState<string>('');
  const [round, setRound] = useState<number>(0);
  useEffect(() => {
    const el: HTMLDivElement | null = boxRef.current;
    if (!el || near) return undefined;
    if (typeof IntersectionObserver === 'undefined') {
      setNear(true);
      return undefined;
    }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) setNear(true);
    }, { rootMargin: '240px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [near]);
  useEffect(() => {
    if (!near) return undefined;
    let live = true;
    setReason('');
    void latest.current.fetchMedia(chatId, msgId, latest.current.att).then((res) => {
      if (!live) return;
      if (res.image) setImage(res.image);
      else setReason(res.reason || '图片没取到');
    });
    return () => {
      live = false;
    };
  }, [near, chatId, msgId, resourceKey, round]);
  if (image) {
    return <SentImages images={[{ id: image.id, w: image.w || undefined, h: image.h || undefined, kind: 'sent' }]} />;
  }
  return (
    <div ref={boxRef} className="im-att-img-wait" data-testid="im-att-image">
      {reason ? (
        <button type="button" className="im-att-retry" onClick={() => setRound((n: number) => n + 1)} title="点一下再试">
          <AttachmentCard att={att} note={`${reason}，点一下再试`} />
        </button>
      ) : (
        <div className="im-att-img-skeleton" role="status" aria-label="图片加载中">
          <ImageIcon aria-hidden="true" />
        </div>
      )}
    </div>
  );
};

export const ImChatApp: React.FC<{
  app: WorkbenchAppItem;
  paneActive: boolean;
}> = ({ app, paneActive }) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const { data: snap } = useSnapshot();
  const im = useImChat(app, paneActive);

  const [composerText, setComposerText] = useState<string>('');
  const [selectedMentions, setSelectedMentions] = useState<PluginImMention[]>([]);
  const [mentionTrigger, setMentionTrigger] = useState<{ start: number; end: number; query: string } | null>(null);
  const [mentionForceOpen, setMentionForceOpen] = useState<boolean>(false);
  const [mentionIdx, setMentionIdx] = useState<number>(0);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const composingRef = useRef<boolean>(false);
  const searchComposingRef = useRef<boolean>(false);
  const prevScrollAnchorRef = useRef<{ height: number; top: number } | null>(null);
  const prevMsgCountRef = useRef<number>(0);

  const hasActivePane: boolean = Boolean(im.selectedChatId || im.draftDm);
  const isGroupChat: boolean = Boolean(im.selectedChat && im.selectedChat.chatType !== 'dm');
  const canSend: boolean = app.capabilities.send_text !== false;
  const canReply: boolean = app.capabilities.reply !== false;
  const canReplyInThread: boolean = Boolean(app.capabilities.reply_in_thread) && isGroupChat;
  const canMentions: boolean = app.capabilities.mentions !== false && isGroupChat;
  const allowMentionAll: boolean = Boolean(app.capabilities.mention_all) && isGroupChat;
  const canSeeImages: boolean = Boolean(app.capabilities.media_read);

  // 桌面端首屏拉到会话列表后自动选中首条，手机端先停在会话列表由用户点进聊天流
  useEffect(() => {
    if (!desktop || im.selectedChatId || im.draftDm || !im.chats.length) return;
    im.selectChat(im.chats[0].chatId, im.chats[0]);
  }, [desktop, im.chats, im.draftDm, im.selectChat, im.selectedChatId]);

  // 切换会话时重置输入框与 @ 浮层
  useEffect(() => {
    setComposerText('');
    setSelectedMentions([]);
    setMentionTrigger(null);
    setMentionForceOpen(false);
    setMentionIdx(0);
    prevMsgCountRef.current = 0;
  }, [im.selectedChatId, im.draftDm?.draftTarget?.contact_id]);

  // 上拉翻页后保持阅读锚点；新消息到达且原本接近底部时自动贴底
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = feedRef.current;
    if (!el) return;
    if (prevScrollAnchorRef.current) {
      const { height, top } = prevScrollAnchorRef.current;
      prevScrollAnchorRef.current = null;
      const delta: number = el.scrollHeight - height;
      if (delta > 0) el.scrollTop = top + delta;
      prevMsgCountRef.current = im.messages.length;
      return;
    }
    const prevCount: number = prevMsgCountRef.current;
    prevMsgCountRef.current = im.messages.length;
    if (im.messages.length > prevCount) {
      const nearBottom: boolean = prevCount === 0 || el.scrollHeight - el.clientHeight - el.scrollTop < 140;
      if (nearBottom) el.scrollTop = el.scrollHeight;
    }
  }, [im.messages]);

  const mentionOpen: boolean = canMentions && Boolean(mentionTrigger || mentionForceOpen);

  const filteredMembers: ImMember[] = useMemo(() => {
    if (!mentionOpen) return [];
    return filterMembersLocal(im.members, mentionTrigger?.query ?? '', {
      allowMentionAll,
      totalCount: im.membersTotal,
    });
  }, [allowMentionAll, im.members, im.membersTotal, mentionOpen, mentionTrigger?.query]);

  useEffect(() => {
    setMentionIdx(0);
  }, [mentionTrigger?.query, mentionOpen]);

  const openMentionPopup = useCallback(
    (force: boolean): void => {
      if (!canMentions || !im.selectedChatId) return;
      void im.ensureMembersLoaded(im.selectedChatId);
      if (force) {
        const ta: HTMLTextAreaElement | null = composerRef.current;
        const pos: number = ta?.selectionStart ?? composerText.length;
        const existing = detectAtTrigger(composerText, pos);
        if (existing) {
          setMentionTrigger(existing);
          setMentionForceOpen(true);
          ta?.focus();
          return;
        }
        const needSpace: boolean = pos > 0 && !/\s/u.test(composerText[pos - 1] ?? '');
        const insert: string = needSpace ? ' @' : '@';
        const nextVal = `${composerText.slice(0, pos)}${insert}${composerText.slice(pos)}`;
        const nextPos: number = pos + insert.length;
        setComposerText(nextVal);
        setMentionTrigger({ start: nextPos - 1, end: nextPos, query: '' });
        setMentionForceOpen(true);
        window.requestAnimationFrame(() => {
          ta?.focus();
          ta?.setSelectionRange(nextPos, nextPos);
        });
      }
    },
    [canMentions, composerText, im],
  );

  const closeMentionPopup = useCallback((): void => {
    setMentionTrigger(null);
    setMentionForceOpen(false);
    setMentionIdx(0);
  }, []);

  const pickMember = useCallback(
    (member: ImMember): void => {
      const ta: HTMLTextAreaElement | null = composerRef.current;
      const curPos: number = ta?.selectionStart ?? composerText.length;
      const trigger = mentionTrigger ?? { start: curPos, end: curPos };
      const { nextText, nextCursor, nextMentions } = applyMentionPick(
        composerText,
        trigger,
        member,
        selectedMentions,
      );
      setComposerText(nextText);
      setSelectedMentions(nextMentions);
      closeMentionPopup();
      window.requestAnimationFrame(() => {
        ta?.focus();
        ta?.setSelectionRange(nextCursor, nextCursor);
      });
    },
    [closeMentionPopup, composerText, mentionTrigger, selectedMentions],
  );

  const onComposerChange = (e: React.ChangeEvent<HTMLTextAreaElement>): void => {
    const val: string = e.target.value;
    const cursor: number = e.target.selectionStart ?? val.length;
    setComposerText(val);
    if (!canMentions || !im.selectedChatId) {
      closeMentionPopup();
      return;
    }
    const trig = detectAtTrigger(val, cursor);
    if (trig) {
      setMentionTrigger(trig);
      setMentionForceOpen(false);
      void im.ensureMembersLoaded(im.selectedChatId);
    } else {
      closeMentionPopup();
    }
  };

  const handleSend = useCallback(async (): Promise<void> => {
    if (!canSend || im.sending) return;
    const text: string = composerText.trim();
    if (!text) return;
    closeMentionPopup();
    const res = await im.sendMessage(text, selectedMentions);
    if (!res.keepDraft) {
      setComposerText('');
      setSelectedMentions([]);
    }
  }, [canSend, closeMentionPopup, composerText, im, selectedMentions]);

  const onComposerKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.nativeEvent.isComposing || composingRef.current || e.keyCode === 229) return;
    if (mentionOpen && filteredMembers.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setMentionIdx((i: number) => (i + 1) % filteredMembers.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setMentionIdx((i: number) => (i - 1 + filteredMembers.length) % filteredMembers.length);
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        const picked: ImMember | undefined = filteredMembers[Math.min(mentionIdx, filteredMembers.length - 1)];
        if (picked) pickMember(picked);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        closeMentionPopup();
        return;
      }
    } else if (mentionOpen && e.key === 'Escape') {
      e.preventDefault();
      closeMentionPopup();
      return;
    }
    if (desktop && e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  };

  const onFeedScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el: HTMLDivElement = e.currentTarget;
    if (el.scrollTop < 64 && im.messagesHasMore && !im.loadingOlder && !im.messagesLoading) {
      prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
      void im.loadOlderMessages();
    }
  };

  const activeChatTitle: string = im.draftDm?.title || im.selectedChat?.title || app.title;
  const activeChatSubtitle: string = im.draftDm
    ? [im.draftDm.subtitle, '新私聊'].filter(Boolean).join(' · ')
    : im.selectedChat
      ? [
          im.selectedChat.chatType === 'dm' ? '私聊' : im.selectedChat.chatType === 'topic' ? '话题群' : '群聊',
          im.selectedChat.subtitle,
        ]
          .filter(Boolean)
          .join(' · ')
      : '';
  const activeOpenUrl: string | null = im.draftDm?.openUrl || im.selectedChat?.openUrl || app.externalUrl;

  // 转给管家 / 开新话题：严格只预填草稿，绝不自动发送
  const prefillToButler = (msg: ImMessage): void => {
    const quote: string = formatImMessageDraft({
      appTitle: app.shortTitle || app.title,
      chatTitle: activeChatTitle,
      senderName: msg.sender.name,
      text: msg.text || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
      openUrl: msg.openUrl || activeOpenUrl,
    });
    const butlerKey: string | null = snap?.butler_key ?? null;
    if (butlerKey) {
      setDraft(butlerKey, withQuote(quote, getDraft(butlerKey)));
      void navigate('/butler');
      toast.success('已预填至管家草稿，确认后再发送');
      return;
    }
    setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
    void navigate('/new');
    toast.success('已预填至新话题草稿，确认后再开始');
  };

  const prefillToNewTopic = (msg: ImMessage): void => {
    const quote: string = formatImMessageDraft({
      appTitle: app.shortTitle || app.title,
      chatTitle: activeChatTitle,
      senderName: msg.sender.name,
      text: msg.text || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
      openUrl: msg.openUrl || activeOpenUrl,
    });
    setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
    void navigate('/new');
    toast.success('已预填至新话题草稿，补充后即可开始任务');
  };

  const isSearching: boolean = im.searchQuery.trim().length > 0;
  // 合并本地命中会话 + 远端 im_chats_search 命中群聊（按 chatId 去重）
  const mergedSearchChats: ImChatSummary[] = useMemo(() => {
    if (!isSearching) return [];
    const seen = new Set<string>();
    const out: ImChatSummary[] = [];
    for (const c of [...im.visibleChats, ...im.searchChats]) {
      if (seen.has(c.chatId)) continue;
      seen.add(c.chatId);
      out.push(c);
    }
    return out;
  }, [im.searchChats, im.visibleChats, isSearching]);

  const showListPane: boolean = desktop || !hasActivePane;
  const showChatPane: boolean = desktop || hasActivePane;

  const renderChatRow = (c: ImChatSummary): React.ReactNode => {
    const isOn: boolean = !im.draftDm && im.selectedChatId === c.chatId;
    const toneIdx: number = avatarToneIndex(c.chatId);
    const timeText: string = formatImClock(c.lastTs);
    const hasDot: boolean = c.dirty || c.unreadHint === 'dot';
    const hasCount: boolean = c.unreadHint === 'count' && c.unreadCount > 0;
    return (
      <button
        key={c.chatId}
        type="button"
        className={`im-chat-row${isOn ? ' on' : ''}`}
        data-testid={`im-chat-row-${c.chatId}`}
        onClick={() => im.selectChat(c.chatId, c)}
      >
        <span className={`im-av tone-${toneIdx}${c.chatType === 'dm' ? ' round' : ''}`} aria-hidden="true">
          <span>{c.avatarFallback}</span>
          {hasDot ? <i className="im-av-dirty" title="有新动态（不标已读）" /> : null}
        </span>
        <div className="im-chat-meta">
          <div className="im-chat-top">
            <span className="im-chat-name">{c.title}</span>
            {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
          </div>
          <div className="im-chat-sub">
            <span className="im-chat-snip">{c.lastSnippet || c.subtitle || (c.chatType === 'dm' ? '私聊' : '群聊')}</span>
            {c.chatType !== 'dm' ? <span className="im-mini-tag short">群</span> : null}
            {hasCount ? (
              <span className="im-unread-cnt short" aria-label={`${c.unreadCount} 条未读`}>
                {c.unreadCount > 99 ? '99+' : c.unreadCount}
              </span>
            ) : null}
          </div>
        </div>
      </button>
    );
  };

  return (
    <div
      className={`im-shell${hasActivePane ? ' has-chat' : ''}`}
      data-testid="im-chat-app"
      data-plugin-id={app.pluginId}
      data-entry-id={app.entryId}
    >
      {/* 左栏：会话列表与搜联系人/搜群 */}
      {showListPane ? (
        <section className="im-list-pane" aria-label="会话列表" data-testid="im-list-pane">
          <header className="im-list-top">
            <div className="im-app-head">
              {!desktop ? (
                <button
                  type="button"
                  className="im-m-ico"
                  aria-label="返回消息大厅"
                  data-testid="im-mobile-back-lobby"
                  onClick={() => void navigate('/lobby')}
                >
                  <ArrowLeft aria-hidden="true" />
                </button>
              ) : null}
              <div className="im-app-title-wrap">
                <h1 className="im-app-title">{app.title}</h1>
                {!desktop ? <span className="im-app-sub">{im.readonlyNotice}</span> : null}
              </div>
              {desktop ? (
                <span className="im-ro-pill short" title={im.readonlyNotice} data-testid="im-readonly-pill">
                  <ShieldCheck aria-hidden="true" />
                  <span>看消息不标已读</span>
                </span>
              ) : null}
              <button
                type="button"
                className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                aria-label="刷新会话列表"
                title="刷新会话列表"
                disabled={im.chatsLoading}
                onClick={() => void im.refreshChatList()}
              >
                <RefreshCw className={im.chatsLoading ? 'im-spin' : undefined} aria-hidden="true" />
              </button>
            </div>

            <div className="im-search-box">
              <Search className="im-search-ic" aria-hidden="true" />
              <input
                type="search"
                className="im-search-input"
                value={im.searchQuery}
                placeholder="搜联系人发起私聊、搜群聊…"
                aria-label="搜联系人或群聊"
                data-testid="im-search-input"
                onCompositionStart={() => { searchComposingRef.current = true; }}
                onCompositionEnd={() => { searchComposingRef.current = false; }}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => im.setSearchQuery(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.nativeEvent.isComposing || searchComposingRef.current || e.keyCode === 229) return;
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    im.triggerRemoteSearch();
                  } else if (e.key === 'Escape' && im.searchQuery) {
                    e.preventDefault();
                    im.clearSearch();
                  }
                }}
              />
              {im.searchQuery ? (
                <button
                  type="button"
                  className="im-search-clear"
                  aria-label="清空搜索"
                  onClick={im.clearSearch}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </div>

            {!isSearching ? (
              <div className="im-seg-tabs" role="tablist" aria-label="会话筛选" data-testid="im-filter-tabs">
                {FILTER_TABS.map((tb) => {
                  const on: boolean = im.filter === tb.key;
                  return (
                    <button
                      key={tb.key}
                      type="button"
                      role="tab"
                      aria-selected={on}
                      className={`im-seg-btn${on ? ' on' : ''}`}
                      data-testid={`im-filter-${tb.key}`}
                      onClick={() => im.setFilter(tb.key)}
                    >
                      {tb.label}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </header>

          {im.permError && !desktop ? (
            <div className="im-perm-banner" role="alert" data-testid="im-perm-banner">
              <div className="im-perm-body">
                <ShieldAlert aria-hidden="true" />
                <span>{im.permError.reauthHint || im.permError.errorText}</span>
              </div>
              <Link to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`} className="im-perm-btn">
                去插件设置
              </Link>
            </div>
          ) : null}

          <div className="im-list-scroll" data-testid="im-list-scroll">
            {isSearching ? (
              <>
                <div className="im-sec-label">
                  <span>联系人（发起私聊）</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : im.searchContacts.length}</span>
                </div>
                {im.searchContacts.length > 0 ? (
                  im.searchContacts.map((ct: ImContact) => (
                    <button
                      key={ct.contactId}
                      type="button"
                      className="im-chat-row"
                      data-testid={`im-contact-row-${ct.contactId}`}
                      onClick={() => void im.openContactDm(ct)}
                    >
                      <span className={`im-av round tone-${avatarToneIndex(ct.contactId)}`} aria-hidden="true">
                        {ct.avatarFallback}
                      </span>
                      <div className="im-chat-meta">
                        <div className="im-chat-top">
                          <span className="im-chat-name">{ct.name}</span>
                          <span className={`im-mini-tag short${ct.hasChatted ? '' : ' is-accent'}`}>
                            {ct.hasChatted ? '已聊过' : '发起私聊'}
                          </span>
                        </div>
                        <div className="im-chat-sub">
                          <span className="im-chat-snip">{ct.subtitle || (ct.kind === 'bot' ? '机器人 / 应用' : '联系人')}</span>
                        </div>
                      </div>
                    </button>
                  ))
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading ? '正在检索联系人…' : '没有找到匹配的联系人，按回车可立即重试远端搜索'}
                  </p>
                )}

                <div className="im-sec-label">
                  <span>群聊与已有会话</span>
                  <span className="im-sec-cnt short">{mergedSearchChats.length}</span>
                </div>
                {mergedSearchChats.length > 0 ? (
                  mergedSearchChats.map(renderChatRow)
                ) : (
                  <p className="im-list-hint">{im.searchLoading ? '正在检索群聊…' : '没有找到匹配的群聊，换个关键词或按回车重新检索'}</p>
                )}
                {im.searchIndexNotice ? (
                  <p className="im-index-note" data-testid="im-search-delay-note">
                    {im.searchIndexNotice}
                  </p>
                ) : null}
              </>
            ) : im.chatsError && !im.chats.length ? (
              <div className="im-empty-box" role="alert">
                <p>{im.chatsError}</p>
                <button type="button" className="btn sm" onClick={() => void im.refreshChatList()}>
                  重试加载
                </button>
              </div>
            ) : im.chatsLoading && !im.chats.length ? (
              <div className="im-empty-box" role="status">正在加载会话列表…</div>
            ) : im.visibleChats.length === 0 ? (
              <div className="im-empty-box">
                <p>当前筛选下还没有会话</p>
                <span>可在上方搜索联系人发起私聊，或搜索群聊名称。</span>
              </div>
            ) : (
              <>
                {im.visibleChats.map(renderChatRow)}
                {im.chatsHasMore ? (
                  <button
                    type="button"
                    className="im-load-more-btn"
                    disabled={im.chatsLoading}
                    onClick={() => void im.loadMoreChats()}
                  >
                    {im.chatsLoading ? '加载中…' : '加载更多会话'}
                  </button>
                ) : null}
              </>
            )}
          </div>
        </section>
      ) : null}

      {/* 右栏：消息流与输入框 */}
      {showChatPane ? (
        <section className="im-chat-pane" aria-label="聊天内容" data-testid="im-chat-pane">
          {!hasActivePane ? (
            <div className="im-empty-pane">
              <p className="im-empty-pane-title">选择一个会话开始浏览</p>
              <p className="im-empty-pane-sub">{im.readonlyNotice}</p>
            </div>
          ) : (
            <>
              <header className="im-chat-hdr">
                <div className="im-chat-hdr-l">
                  {!desktop ? (
                    <button
                      type="button"
                      className="im-m-ico"
                      aria-label="返回会话列表"
                      data-testid="im-mobile-back-list"
                      onClick={im.clearSelection}
                    >
                      <ArrowLeft aria-hidden="true" />
                    </button>
                  ) : null}
                  <span
                    className={`im-av tone-${avatarToneIndex(im.selectedChatId || im.draftDm?.title || 'dm')}${!isGroupChat ? ' round' : ''}`}
                    aria-hidden="true"
                  >
                    {im.selectedChat?.avatarFallback || (activeChatTitle ? Array.from(activeChatTitle)[0] : '?')}
                  </span>
                  <div className="im-chat-hdr-txt">
                    <h2 className="im-chat-hdr-title" data-testid="im-chat-title">{activeChatTitle}</h2>
                    <span className="im-chat-hdr-sub">{activeChatSubtitle}</span>
                  </div>
                </div>
                <div className="im-chat-hdr-r">
                  {desktop && canMentions ? (
                    <button
                      type="button"
                      className="im-hdr-btn"
                      data-testid="im-hdr-mention-btn"
                      onClick={() => openMentionPopup(true)}
                    >
                      <Users aria-hidden="true" />
                      <span>@ 群成员</span>
                    </button>
                  ) : null}
                  {activeOpenUrl ? (
                    <a
                      href={activeOpenUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={desktop ? 'im-hdr-btn' : 'im-m-ico'}
                      aria-label={app.openExternalLabel}
                      title={app.openExternalLabel}
                      data-testid="im-open-external"
                    >
                      {desktop ? <span>{app.openExternalLabel}</span> : null}
                      <ExternalLink aria-hidden="true" />
                    </a>
                  ) : null}
                </div>
              </header>

              {/* -32008 缺权限或登录引导横幅 */}
              {im.permError ? (
                <div className="im-perm-banner" role="alert" data-testid="im-perm-banner">
                  <div className="im-perm-body">
                    <ShieldAlert aria-hidden="true" />
                    <div className="im-perm-text">
                      <span>{im.permError.reauthHint || im.permError.errorText}</span>
                      {im.permError.missingScopes.length > 0 ? (
                        <span className="im-perm-scopes">
                          缺失权限：{im.permError.missingScopes.join('、')}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  <div className="im-perm-acts">
                    <Link
                      to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`}
                      className="im-perm-btn"
                      data-testid="im-perm-settings-link"
                    >
                      前往授权设置
                    </Link>
                    <button
                      type="button"
                      className="im-ico-btn"
                      aria-label="收起提示"
                      onClick={im.dismissPermError}
                    >
                      <X aria-hidden="true" />
                    </button>
                  </div>
                </div>
              ) : null}

              {im.rateLimitNote ? (
                <div className="im-warn-strip" role="status">
                  <AlertTriangle aria-hidden="true" />
                  <span>{im.rateLimitNote}</span>
                </div>
              ) : null}

              {/* 消息流 */}
              <div
                ref={feedRef}
                className="im-msg-feed"
                data-testid="im-msg-feed"
                onScroll={onFeedScroll}
              >
                {im.draftDm ? (
                  <div className="im-empty-dm" data-testid="im-empty-dm">
                    <span className={`im-av lg round tone-${avatarToneIndex(im.draftDm.title)}`} aria-hidden="true">
                      {Array.from(im.draftDm.title)[0] ?? '?'}
                    </span>
                    <h3>开始与 {im.draftDm.title} 私聊</h3>
                    <p>还没聊过，发出第一条消息后就会建立私聊。</p>
                  </div>
                ) : im.messagesError && !im.messages.length ? (
                  <div className="im-empty-box" role="alert">
                    <p>{im.messagesError}</p>
                    <button type="button" className="btn sm" onClick={() => void im.refreshActiveChat()}>
                      重新加载
                    </button>
                  </div>
                ) : im.messagesLoading && !im.messages.length ? (
                  <div className="im-empty-box" role="status">正在加载消息…</div>
                ) : (
                  <>
                    {im.messagesHasMore ? (
                      <div className="im-older-wrap">
                        <button
                          type="button"
                          className="im-older-btn"
                          disabled={im.loadingOlder}
                          data-testid="im-load-older"
                          onClick={() => {
                            const el: HTMLDivElement | null = feedRef.current;
                            if (el) prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                            void im.loadOlderMessages();
                          }}
                        >
                          {im.loadingOlder ? '正在加载更早消息…' : '加载更早消息'}
                        </button>
                      </div>
                    ) : null}

                    {im.messages.length === 0 ? (
                      <div className="im-empty-box">
                        <p>这个会话里还没有消息</p>
                        <span>{canSend ? '在下方输入框写一句即可发出。' : '当前会话为只读浏览模式。'}</span>
                      </div>
                    ) : (
                      im.messages.map((m: ImMessage) => {
                        const segments = splitMentionSegments(m.text, m.mentions);
                        const when: string = formatImClock(m.createdAt);
                        return (
                          <article
                            key={m.msgId}
                            className={`im-msg-item${m.sender.isSelf ? ' is-self' : ''}`}
                            data-testid="im-msg-item"
                            data-local-status={m.localStatus || undefined}
                          >
                            <span
                              className={`im-av sm round tone-${avatarToneIndex(m.sender.id || m.sender.name)}`}
                              aria-hidden="true"
                            >
                              {Array.from(m.sender.name)[0] ?? '?'}
                            </span>
                            <div className="im-msg-body-wrap">
                              <div className="im-msg-who">
                                <span className="im-msg-sender">{m.sender.name}</span>
                                {m.sender.kind === 'bot' ? <span className="im-mini-tag short">应用</span> : null}
                                {when ? <span className="im-time-tag short">{when}</span> : null}
                              </div>

                              <div className={`im-msg-bubble${m.deleted ? ' is-deleted' : ''}`}>
                                {m.replyTo ? (
                                  <div className="im-msg-quote" data-testid="im-msg-quote">
                                    {m.replyTo.senderName ? `${m.replyTo.senderName}：` : ''}
                                    {m.replyTo.snippet || '引用了一条消息'}
                                  </div>
                                ) : null}
                                {m.deleted ? (
                                  <p className="im-msg-text">（该消息已撤回或删除）</p>
                                ) : isAttachmentPlaceholder(m.text, m.attachments) ? null : (
                                  <p className="im-msg-text">
                                    {segments.map((seg, idx: number) =>
                                      seg.isMention ? (
                                        <span key={idx} className="im-at-chip">
                                          {seg.text}
                                        </span>
                                      ) : (
                                        <React.Fragment key={idx}>{seg.text}</React.Fragment>
                                      ),
                                    )}
                                  </p>
                                )}
                                {m.attachments.length > 0 ? (
                                  <div className="im-att-list">
                                    {m.attachments.map((att: ImAttachment, aIdx: number) =>
                                      canSeeImages && att.resourceKey && isImageKind(att) && im.selectedChatId ? (
                                        <ChatImage
                                          key={`${att.resourceKey}-${aIdx}`}
                                          att={att}
                                          chatId={im.selectedChatId}
                                          msgId={m.msgId}
                                          fetchMedia={im.fetchMedia}
                                        />
                                      ) : (
                                        <AttachmentCard key={aIdx} att={att} />
                                      ),
                                    )}
                                  </div>
                                ) : null}
                              </div>

                              {m.localStatus ? (
                                <div
                                  className={`im-send-state is-${m.localStatus}`}
                                  data-testid={`im-send-state-${m.localStatus}`}
                                  role={m.localStatus === 'uncertain' || m.localStatus === 'not_sent' ? 'alert' : 'status'}
                                >
                                  {m.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
                                  {m.localStatus === 'uncertain' || m.localStatus === 'not_sent' ? (
                                    <AlertTriangle aria-hidden="true" />
                                  ) : null}
                                  <span>{m.statusNote}</span>
                                </div>
                              ) : null}

                              {!m.deleted && !m.localStatus ? (
                                <div className="im-msg-acts">
                                  {canSend && canReply && im.selectedChatId ? (
                                    <button
                                      type="button"
                                      className="im-act-link"
                                      data-testid="im-act-reply"
                                      onClick={() => {
                                        im.setReplyTo({
                                          msgId: m.msgId,
                                          senderName: m.sender.name,
                                          snippet: (m.text || m.attachments[0]?.summary || '').slice(0, 60),
                                        });
                                        composerRef.current?.focus();
                                      }}
                                    >
                                      <CornerUpLeft aria-hidden="true" />
                                      <span>引用回复</span>
                                    </button>
                                  ) : null}
                                  <button
                                    type="button"
                                    className="im-act-link"
                                    data-testid="im-act-to-butler"
                                    onClick={() => prefillToButler(m)}
                                  >
                                    <Send aria-hidden="true" />
                                    <span>转给管家</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="im-act-link"
                                    data-testid="im-act-to-new"
                                    onClick={() => prefillToNewTopic(m)}
                                  >
                                    <MessageSquarePlus aria-hidden="true" />
                                    <span>开新话题</span>
                                  </button>
                                </div>
                              ) : null}
                            </div>
                          </article>
                        );
                      })
                    )}
                  </>
                )}
              </div>

              {/* 输入框底座与向上浮出的 @ 群成员选择器（严守不裁切红线） */}
              <div className="im-composer-dock" data-testid="im-composer-dock">
                {im.replyTo ? (
                  <div className="im-reply-preview" data-testid="im-reply-preview">
                    <div className="im-reply-preview-txt">
                      <span>回复 {im.replyTo.senderName}：{im.replyTo.snippet || '原消息'}</span>
                      {canReplyInThread ? (
                        <label className="im-thread-toggle">
                          <input
                            type="checkbox"
                            checked={im.replyInThread}
                            onChange={(e: React.ChangeEvent<HTMLInputElement>) => im.setReplyInThread(e.target.checked)}
                          />
                          <span>在话题串内回复</span>
                        </label>
                      ) : null}
                    </div>
                    <button
                      type="button"
                      className="im-ico-btn"
                      aria-label="取消引用回复"
                      onClick={() => im.setReplyTo(null)}
                    >
                      <X aria-hidden="true" />
                    </button>
                  </div>
                ) : null}

                {mentionOpen ? (
                  <div
                    className="im-mention-pop"
                    role="listbox"
                    aria-label="选择要提及的群成员"
                    data-testid="im-mention-pop"
                  >
                    <div className="im-mention-hd">
                      <span>选择提及成员（已按群缓存 5 分钟）</span>
                      {desktop ? <span className="im-mention-kbd">↑↓ Enter</span> : null}
                    </div>
                    {im.membersLoading && !filteredMembers.length ? (
                      <div className="im-mention-empty">正在读取群成员…</div>
                    ) : filteredMembers.length === 0 ? (
                      <div className="im-mention-empty">未匹配到群成员</div>
                    ) : (
                      <div className="im-mention-list">
                        {filteredMembers.map((mem: ImMember, idx: number) => (
                          <button
                            key={mem.id}
                            type="button"
                            role="option"
                            aria-selected={idx === mentionIdx}
                            className={`im-mention-row${idx === mentionIdx ? ' active' : ''}`}
                            data-testid={`im-mention-opt-${mem.id}`}
                            onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
                            onMouseEnter={() => setMentionIdx(idx)}
                            onClick={() => pickMember(mem)}
                          >
                            <span className={`im-mention-av${mem.isAll ? ' is-all' : ''}`} aria-hidden="true">
                              {mem.isAll ? '@' : (Array.from(mem.name)[0] ?? '?')}
                            </span>
                            <div className="im-mention-meta">
                              <span className="im-mention-name">{mem.name}</span>
                              {mem.subtitle ? <span className="im-mention-sub">{mem.subtitle}</span> : null}
                            </div>
                          </button>
                        ))}
                      </div>
                    )}
                    {im.membersTruncated ? (
                      <div className="im-mention-foot" data-testid="im-members-truncated">
                        {im.membersTruncatedNotice || '大群成员列表已截断，可输入关键词收紧范围'}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {!canSend ? (
                  <div className="im-readonly-dock" data-testid="im-readonly-dock">
                    <span>当前应用仅声明只读浏览权限，不提供发信输入框。</span>
                    {activeOpenUrl ? (
                      <a href={activeOpenUrl} target="_blank" rel="noopener noreferrer" className="im-perm-btn">
                        {app.openExternalLabel}
                      </a>
                    ) : null}
                  </div>
                ) : (
                  <div className="im-composer-card">
                    {selectedMentions.length > 0 ? (
                      <div className="im-mention-tags" data-testid="im-mention-tags">
                        {selectedMentions.map((m: PluginImMention) => (
                          <span key={m.id} className="im-m-pill short">
                            <span>@{m.name}</span>
                            <button
                              type="button"
                              aria-label={`移除提及 ${m.name}`}
                              onClick={() =>
                                setSelectedMentions((prev: PluginImMention[]) =>
                                  prev.filter((x: PluginImMention) => x.id !== m.id),
                                )
                              }
                            >
                              ×
                            </button>
                          </span>
                        ))}
                      </div>
                    ) : null}
                    <textarea
                      ref={composerRef}
                      className="im-composer-ta"
                      rows={desktop ? 2 : 1}
                      value={composerText}
                      disabled={im.sending}
                      placeholder={
                        im.draftDm
                          ? `给 ${im.draftDm.title} 发第一条私聊消息…`
                          : isGroupChat
                            ? `发消息到 ${activeChatTitle}… 输入 @ 选择群成员`
                            : `发私聊给 ${activeChatTitle}…`
                      }
                      aria-label="输入消息内容"
                      data-testid="im-composer-input"
                      onCompositionStart={() => { composingRef.current = true; }}
                      onCompositionEnd={() => { composingRef.current = false; }}
                      onChange={onComposerChange}
                      onKeyDown={onComposerKeyDown}
                    />
                    <div className="im-composer-bar">
                      <div className="im-composer-tools">
                        {canMentions ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="提及群成员"
                            data-testid="im-tool-mention"
                            onClick={() => openMentionPopup(true)}
                          >
                            <AtSign aria-hidden="true" />
                            {desktop ? <span>提及</span> : null}
                          </button>
                        ) : null}
                        {desktop ? (
                          <span className="im-idem-hint">四层幂等防重 · 仅文本与 @ 提及</span>
                        ) : null}
                      </div>
                      <button
                        type="button"
                        className="im-send-btn"
                        disabled={im.sending || !composerText.trim()}
                        aria-label={im.sending ? '发送中' : '发送消息'}
                        data-testid="im-send-btn"
                        onClick={() => void handleSend()}
                      >
                        <Send aria-hidden="true" />
                        <span>{im.sending ? '发送中…' : '发送'}</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}
        </section>
      ) : null}
    </div>
  );
};
