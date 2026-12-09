/**
 * 通用 im_chat 工作台聊天客户端（零平台硬编码、全内存态、遵守 tokens.css 与手机适配规范）：
 * - 桌面端双栏（312px 会话/搜索栏 + 消息流与富媒体输入卡），<= 639px 窄分屏与手机端统一单栏钻取并保留返回按钮；
 * - 自适应多行置顶网格（默认 2 行 + 末格展开圆钮与折叠未读汇总角标 + 底部收起条）；
 * - 0 ms 本地优先秒搜（覆盖主列表与置顶，防抖期不闪假空态，带头像、关键词高亮与 ↑↓ ↵ Esc 键盘导航）；
 * - 消息流支持居中日期分隔、同人 5 分钟消息合并、结构化卡片与摘要卡、普通消息链接识别、固定比例图片骨架、
 *   普通文件下载、引用点击定位闪动、悬停复制/引用/转管家/开新话题，以及失败重试或刷新核对；
 * - 输入框按能力位接入图片/文件上传（选图、选文件、粘贴截图、拖拽蒙层、静态图发前缩放去 EXIF）、按会话记草稿与自动撑高。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  AtSign,
  BellOff,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  CornerUpLeft,
  Download,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  Inbox,
  Loader2,
  MessageCircle,
  MessageSquarePlus,
  Paperclip,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  Trash2,
  Users,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { PluginImMention, SayFile } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { localImage, useAttachments, type Attachment } from './attachments';
import { shortWhen } from './format';
import { ImCardView, ImSummaryCardView } from './ImCardView';
import { prepareImFiles } from './imImagePrep';
import { withQuote } from './progressData';
import { SentImages, useShownImageUrl } from './TurnImages';
import type { WorkbenchAppItem } from './workbenchApps';
import {
  applyMentionPick,
  avatarToneIndex,
  chatPreview,
  computePinnedCollapse,
  dateDividerLabel,
  detectAtTrigger,
  filterMembersLocal,
  folderPreview,
  formatAttachmentSize,
  formatDuration,
  formatImMessageDraft,
  imChatMemory,
  groupDisplayMessages,
  highlightQuerySegments,
  isAttachmentPlaceholder,
  isTopicRootMessage,
  listWhen,
  messageDayKey,
  shouldMergeMessages,
  splitMessageSegments,
  type ImAttachment,
  type ImCardBlock,
  type ImChatFilter,
  type ImChatSummary,
  type ImContact,
  type ImDisplayRow,
  type ImFolder,
  type ImMediaImage,
  type ImMember,
  type ImMessage,
  type ImReplyRef,
  type ImSearchMessageHit,
  type ImSystemNotice,
  type ImThreadPreviewReply,
  type ImThreadSummary,
} from './imChat';
import { useImChat, type ImOpenThreadTarget } from './useImChat';
import './imChat.css';

const NEW_TOPIC_DRAFT_KEY = '__new_topic__';

/** 筛选页签：未读、@我 只在插件声明了对应能力时出现 */
const FILTER_TABS: readonly { key: ImChatFilter; label: string; cap?: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'unread', label: '未读', cap: 'filter_unread' },
  { key: 'mention', label: '@我', cap: 'filter_mention' },
  { key: 'dm', label: '私聊' },
  { key: 'group', label: '群聊' },
];

interface SavedChatDraft {
  text: string;
  mentions: PluginImMention[];
  replyTo: ImReplyRef | null;
  replyInThread: boolean;
}

type SearchNavItem =
  | { kind: 'chat'; key: string; chat: ImChatSummary }
  | { kind: 'contact'; key: string; contact: ImContact }
  | { kind: 'message'; key: string; hit: ImSearchMessageHit };

const NOOP_SUB = (): (() => void) => () => undefined;

/** 头像：按 (scope, avatarKey) 细粒度订阅内存头像编号，单头像到达仅重绘自身，绝不触发列表/消息流整树重渲染 */
const ImAvatar: React.FC<{
  scope?: string;
  avatarKey?: string;
  imageId?: string;
  fallback: React.ReactNode;
  tone: number;
  size?: 'xs' | 'sm' | 'lg';
  extra?: string;
  children?: React.ReactNode;
}> = React.memo(function ImAvatar({ scope, avatarKey, imageId, fallback, tone, size, extra, children }) {
  const subscribe = useCallback(
    (onChange: () => void) => (scope && avatarKey ? imChatMemory.subscribeAvatar(scope, avatarKey, onChange) : NOOP_SUB()),
    [scope, avatarKey],
  );
  const getSnapshot = useCallback(
    () => (scope && avatarKey ? imChatMemory.avatar(scope, avatarKey) : undefined),
    [scope, avatarKey],
  );
  const subscribedId: string | undefined = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const resolvedId: string | undefined = imageId ?? subscribedId;
  const [url, onBroken] = useShownImageUrl(resolvedId);
  const cls: string = ['im-av', 'round', `tone-${tone}`, size, url ? 'has-img' : '', extra].filter(Boolean).join(' ');
  return (
    <span className={cls} aria-hidden="true">
      {url ? <img src={url} alt="" className="im-av-img" decoding="async" draggable={false} onError={onBroken} /> : <span>{fallback}</span>}
      {children}
    </span>
  );
});

/** 头像角上的未读：有数写数（免打扰变灰），只有“有新消息”时一个小圆点 */
const UnreadMark: React.FC<{ count: number; dot: boolean; muted: boolean; localHint?: boolean }> = ({
  count,
  dot,
  muted,
  localHint,
}) => {
  const tip: string | undefined = localHint ? '仅在工作台本地消红点，不改原应用已读' : undefined;
  if (count > 0) {
    return (
      <span className={`im-av-num short${muted ? ' is-muted' : ''}`} aria-label={`${count} 条未读`} title={tip}>
        {count > 99 ? '99+' : count}
      </span>
    );
  }
  return dot ? <i className={`im-av-dirty${muted ? ' is-muted' : ''}`} title={tip} /> : null;
};

const HighlightText: React.FC<{ text: string; query: string }> = ({ text, query }) => {
  const parts = highlightQuerySegments(text, query);
  return (
    <>
      {parts.map((p, idx) =>
        p.hit ? (
          <mark key={idx} className="im-hl">
            {p.text}
          </mark>
        ) : (
          <React.Fragment key={idx}>{p.text}</React.Fragment>
        ),
      )}
    </>
  );
};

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

function skeletonSizeOf(w?: number, h?: number, aspectRatio?: number): { width: number; height: number } {
  const maxW = 240;
  const maxH = 200;
  let ratio = 220 / 140;
  if (w && h && w > 0 && h > 0) ratio = w / h;
  else if (aspectRatio && aspectRatio > 0) ratio = aspectRatio;
  const clamped = Math.max(0.55, Math.min(2.4, ratio));
  if (clamped >= 1) {
    const width = maxW;
    const height = Math.max(96, Math.round(width / clamped));
    return { width, height: Math.min(maxH, height) };
  }
  const height = maxH;
  const width = Math.max(120, Math.round(height * clamped));
  return { width: Math.min(maxW, width), height };
}

/** 附件卡：支持在插件声明 media_file_read 时直接点击下载普通文件 */
const AttachmentCard: React.FC<{
  att: ImAttachment;
  note?: string;
  canDownload?: boolean;
  downloading?: boolean;
  onDownload?: () => void;
}> = ({ att, note, canDownload, downloading, onDownload }) => {
  const word: string = ATTACHMENT_WORDS[att.kind] ?? '附件';
  const rawName: string = att.name || att.summary;
  const name: string = !rawName || /^\[[^\]]*\]$/u.test(rawName.trim()) ? word : rawName;
  const sizePart = [formatAttachmentSize(att.sizeBytes), formatDuration(att.durationSec)].filter(Boolean).join(' · ');
  const meta: string = note || (downloading ? '正在下载…' : sizePart || (canDownload ? '点击下载' : '在原应用里看'));
  const inner = (
    <>
      <span className="im-att-ico" aria-hidden="true">
        {isImageKind(att) ? <ImageIcon /> : att.kind === 'file' ? <FileText /> : <Paperclip />}
      </span>
      <div className="im-att-info">
        <div className="im-att-name">{name}</div>
        <div className="im-att-sub">{meta}</div>
      </div>
      {canDownload ? (
        <span className="im-att-dl-ico" aria-hidden="true">
          {downloading ? <Loader2 className="im-spin" /> : <Download />}
        </span>
      ) : null}
    </>
  );
  if (canDownload && onDownload) {
    return (
      <button
        type="button"
        className="im-att-card is-clickable"
        data-testid="im-att-card"
        disabled={downloading}
        onClick={(e) => {
          e.stopPropagation();
          onDownload();
        }}
      >
        {inner}
      </button>
    );
  }
  return (
    <div className="im-att-card" data-testid="im-att-card">
      {inner}
    </div>
  );
};

/** 聊天里的一张图：固定比例骨架不塌成细竖条，滚到眼前换图，拿不到退回可重试附件卡 */
const ChatImage: React.FC<{
  att: ImAttachment;
  chatId: string;
  msgId: string;
  aspectRatio?: number;
  fetchMedia: (chatId: string, msgId: string, att: ImAttachment) => Promise<{ image?: ImMediaImage; reason?: string }>;
}> = ({ att, chatId, msgId, aspectRatio, fetchMedia }) => {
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
  const box = skeletonSizeOf(att.width, att.height, aspectRatio);
  return (
    <div ref={boxRef} className="im-att-img-wait" data-testid="im-att-image">
      {reason ? (
        <button
          type="button"
          className="im-att-retry"
          onClick={(e) => {
            e.stopPropagation();
            setRound((n: number) => n + 1);
          }}
          title="点一下再试"
        >
          <AttachmentCard att={att} note={`${reason}，点一下再试`} />
        </button>
      ) : (
        <div
          className="im-att-img-skeleton"
          style={{ width: `${box.width}px`, height: `${box.height}px` }}
          role="status"
          aria-label="图片加载中"
        >
          <ImageIcon aria-hidden="true" />
        </div>
      )}
    </div>
  );
};

/** 置顶多行网格：默认 2 行，超出时末格让给展开圆钮（带折叠项未读汇总角标），展开后底部给出收起条 */
const ImPinGrid: React.FC<{
  pinned: readonly ImChatSummary[];
  pinnedTotal: number;
  selectedChatId: string;
  hasDraftDm: boolean;
  localMarkRead?: boolean;
  cacheScope: string;
  onSelect: (chat: ImChatSummary) => void;
}> = ({ pinned, pinnedTotal, selectedChatId, hasDraftDm, localMarkRead, cacheScope, onSelect }) => {
  const gridRef = useRef<HTMLDivElement>(null);
  const [cols, setCols] = useState<number>(5);
  const [expanded, setExpanded] = useState<boolean>(false);

  useEffect(() => {
    const el = gridRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const update = (w: number): void => {
      if (w <= 0) return;
      const next: number = Math.max(4, Math.min(7, Math.floor((w + 4) / 56)));
      setCols(next);
    };
    update(el.clientWidth);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) update(entry.contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const plan = useMemo(
    () => computePinnedCollapse(pinned, cols, { expanded, rows: 2, pinnedTotal }),
    [cols, expanded, pinned, pinnedTotal],
  );

  return (
    <div className="im-pin-wrap">
      <div
        ref={gridRef}
        className="im-pin-shelf"
        style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
        role="list"
        aria-label="置顶"
        data-testid="im-pin-shelf"
      >
        {plan.visible.map((c: ImChatSummary) => (
          <button
            key={`pin:${c.chatId}`}
            type="button"
            role="listitem"
            className={`im-pin-item${!hasDraftDm && selectedChatId === c.chatId ? ' on' : ''}`}
            title={c.title}
            data-testid={`im-pin-${c.chatId}`}
            onClick={() => onSelect(c)}
          >
            <ImAvatar scope={cacheScope} avatarKey={c.avatarKey} fallback={c.avatarFallback} tone={avatarToneIndex(c.chatId)}>
              <UnreadMark
                count={c.unreadHint === 'count' ? c.unreadCount : 0}
                dot={c.dirty || c.unreadHint === 'dot'}
                muted={c.muted}
                localHint={localMarkRead}
              />
            </ImAvatar>
            <span className="im-pin-name">{c.title}</span>
          </button>
        ))}

        {plan.showExpand ? (
          <button
            type="button"
            role="listitem"
            className="im-pin-item is-toggle"
            aria-label={`展开全部 ${plan.totalCount} 个置顶`}
            title={`展开全部 ${plan.totalCount} 个置顶`}
            data-testid="im-pin-toggle"
            onClick={() => setExpanded(true)}
          >
            <span className="im-av round im-pin-toggle-av" aria-hidden="true">
              <ChevronDown />
              <UnreadMark
                count={plan.hiddenUnread}
                dot={plan.hiddenHasDot}
                muted={plan.hiddenAllMuted}
                localHint={localMarkRead}
              />
            </span>
            <span className="im-pin-name">展开</span>
          </button>
        ) : null}
      </div>

      {plan.showCollapse ? (
        <button
          type="button"
          className="im-pin-collapse"
          data-testid="im-pin-collapse"
          onClick={() => setExpanded(false)}
        >
          <ChevronUp aria-hidden="true" />
          <span>收起置顶</span>
        </button>
      ) : null}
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

  const shellRef = useRef<HTMLDivElement>(null);
  const [shellWidth, setShellWidth] = useState<number>(1280);

  // 监测容器实际宽度：<= 639px 切单栏钻取，640-960px 话题抽屉覆盖展示，> 960px 右侧分栏并排
  useEffect(() => {
    const el = shellRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const sync = (w: number): void => {
      if (w > 0) setShellWidth(w);
    };
    sync(el.clientWidth);
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) sync(entry.contentRect.width);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const narrowPane: boolean = shellWidth > 0 && shellWidth <= 639;
  const singlePane: boolean = !desktop || narrowPane;
  const drawerOverlay: boolean = desktop && !narrowPane && shellWidth > 639 && shellWidth <= 960;

  const [composerText, setComposerText] = useState<string>('');
  const [topicComposerOpen, setTopicComposerOpen] = useState<boolean>(false);
  const [topicTitle, setTopicTitle] = useState<string>('');
  const [expandedTopics, setExpandedTopics] = useState<Record<string, boolean>>({});
  const [drawerText, setDrawerText] = useState<string>('');
  const [drawerSyncToChat, setDrawerSyncToChat] = useState<boolean>(false);
  const [selectedMentions, setSelectedMentions] = useState<PluginImMention[]>([]);
  const [mentionTrigger, setMentionTrigger] = useState<{ start: number; end: number; query: string } | null>(null);
  const [mentionForceOpen, setMentionForceOpen] = useState<boolean>(false);
  const [mentionIdx, setMentionIdx] = useState<number>(0);
  const [actsMsgId, setActsMsgId] = useState<string>('');
  const [flashMsgId, setFlashMsgId] = useState<string>('');
  const [searchActiveIdx, setSearchActiveIdx] = useState<number>(0);
  const [downloadingKey, setDownloadingKey] = useState<string>('');
  const [dragActive, setDragActive] = useState<boolean>(false);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const topicTitleRef = useRef<HTMLInputElement>(null);
  const imgInputRef = useRef<HTMLInputElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const drawerFeedRef = useRef<HTMLDivElement>(null);
  const drawerTaRef = useRef<HTMLTextAreaElement>(null);
  const drawerImgInputRef = useRef<HTMLInputElement>(null);
  const drawerFileInputRef = useRef<HTMLInputElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const listScrollRef = useRef<HTMLDivElement>(null);
  const dragDepthRef = useRef<number>(0);
  const composingRef = useRef<boolean>(false);
  const drawerComposingRef = useRef<boolean>(false);
  const searchComposingRef = useRef<boolean>(false);
  const prevScrollAnchorRef = useRef<{ height: number; top: number } | null>(null);
  const prevMsgCountRef = useRef<number>(0);
  const drawerScrollAnchorRef = useRef<{ height: number; top: number } | null>(null);
  const drawerPrevCountRef = useRef<number>(0);
  const drawerFocusWantedRef = useRef<boolean>(false);
  const draftsRef = useRef<Map<string, SavedChatDraft>>(new Map());
  const prevDraftKeyRef = useRef<string>('');

  const hasActivePane: boolean = Boolean(im.selectedChatId || im.draftDm);
  const isGroupChat: boolean = Boolean(im.selectedChat && im.selectedChat.chatType !== 'dm');
  const canSendText: boolean = app.capabilities.send_text !== false;
  const canSendImage: boolean = Boolean(app.capabilities.send_image);
  const canSendFile: boolean = Boolean(app.capabilities.send_file);
  const canSend: boolean = canSendText || canSendImage || canSendFile;
  const canReply: boolean = app.capabilities.reply !== false;
  const canReplyInThread: boolean = Boolean(app.capabilities.reply_in_thread) && isGroupChat;
  const canMentions: boolean = app.capabilities.mentions !== false && isGroupChat;
  const allowMentionAll: boolean = Boolean(app.capabilities.mention_all) && isGroupChat;
  const canSeeImages: boolean = Boolean(app.capabilities.media_read);
  const canDownloadFiles: boolean = Boolean(app.capabilities.media_file_read);
  const canLocalMarkRead: boolean = Boolean(app.capabilities.local_mark_read);

  const draftKey: string = im.selectedChatId
    ? `chat:${im.selectedChatId}`
    : im.draftDm?.draftTarget?.contact_id
      ? `dm:${im.draftDm.draftTarget.contact_id}`
      : 'none';
  const atts = useAttachments(`im:${app.key}:${draftKey}`);
  const drawerAtts = useAttachments(`im:${app.key}:drawer:${im.drawerThread?.threadId || 'none'}`);

  // 仅在宽屏双栏时自动选中首条；手机端与 <= 639px 窄分屏停在会话列表，点返回不弹回
  useEffect(() => {
    if (singlePane || im.selectedChatId || im.draftDm || !im.chats.length) return;
    im.selectChat(im.chats[0].chatId, im.chats[0]);
  }, [singlePane, im.chats, im.draftDm, im.selectChat, im.selectedChatId]);

  // 按会话记忆草稿：切换前存下当前文字/提及/引用，切回来原样还原
  const composerStateRef = useRef<SavedChatDraft>({ text: '', mentions: [], replyTo: null, replyInThread: false });
  composerStateRef.current = {
    text: composerText,
    mentions: selectedMentions,
    replyTo: im.replyTo,
    replyInThread: im.replyInThread,
  };

  useEffect(() => {
    const prevKey = prevDraftKeyRef.current;
    if (prevKey && prevKey !== 'none' && prevKey !== draftKey) {
      const cur = composerStateRef.current;
      if (cur.text.trim() || cur.mentions.length || cur.replyTo) {
        draftsRef.current.set(prevKey, { ...cur });
      } else {
        draftsRef.current.delete(prevKey);
      }
    }
    prevDraftKeyRef.current = draftKey;
    const restored = draftKey !== 'none' ? draftsRef.current.get(draftKey) : undefined;
    setComposerText(restored?.text ?? '');
    setSelectedMentions(restored?.mentions ?? []);
    if (restored?.replyTo) {
      im.setReplyTo(restored.replyTo);
      im.setReplyInThread(restored.replyInThread);
    }
    setMentionTrigger(null);
    setMentionForceOpen(false);
    setMentionIdx(0);
    setActsMsgId('');
    setTopicComposerOpen(false);
    setTopicTitle('');
    setExpandedTopics({});
    im.setReadingAtBottom(true);
    prevMsgCountRef.current = 0;
  }, [draftKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // 切换话题抽屉目标时重置草稿，按需聚焦底部回复框
  useEffect(() => {
    setDrawerText('');
    setDrawerSyncToChat(false);
    drawerPrevCountRef.current = 0;
    if (!im.drawerThread) return;
    const shouldFocus: boolean = drawerFocusWantedRef.current || (desktop && im.drawerReplyCount === 0);
    drawerFocusWantedRef.current = false;
    if (shouldFocus) {
      window.requestAnimationFrame(() => drawerTaRef.current?.focus());
    }
  }, [desktop, im.drawerReplyCount, im.drawerThread?.threadId]); // eslint-disable-line react-hooks/exhaustive-deps

  // 输入框随行数自动撑高
  useLayoutEffect(() => {
    const ta = composerRef.current;
    if (!ta) return;
    ta.style.height = 'auto';
    const maxH: number = desktop ? 160 : 110;
    const minH: number = desktop ? 44 : 40;
    ta.style.height = `${Math.max(minH, Math.min(maxH, ta.scrollHeight))}px`;
  }, [composerText, desktop, draftKey, topicComposerOpen]);

  // 抽屉回复框随行数自动撑高
  useLayoutEffect(() => {
    const ta = drawerTaRef.current;
    if (!ta) return;
    ta.style.height = 'auto';
    const maxH: number = desktop ? 112 : 92;
    ta.style.height = `${Math.max(36, Math.min(maxH, ta.scrollHeight))}px`;
  }, [drawerText, desktop, im.drawerThread?.threadId]);

  const activeFeedLen: number = im.isTopicMode ? im.topicThreads.length : im.messages.length;

  // 上拉翻页后保持阅读锚点；新消息/新话题到达且原本接近底部时自动贴底
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = feedRef.current;
    if (!el) return;
    if (prevScrollAnchorRef.current) {
      const { height, top } = prevScrollAnchorRef.current;
      prevScrollAnchorRef.current = null;
      const delta: number = el.scrollHeight - height;
      if (delta > 0) el.scrollTop = top + delta;
      prevMsgCountRef.current = activeFeedLen;
      return;
    }
    const prevCount: number = prevMsgCountRef.current;
    prevMsgCountRef.current = activeFeedLen;
    if (activeFeedLen > prevCount) {
      const nearBottom: boolean = prevCount === 0 || el.scrollHeight - el.clientHeight - el.scrollTop < 140;
      if (nearBottom) el.scrollTop = el.scrollHeight;
    }
  }, [activeFeedLen, im.isTopicMode, im.messages, im.topicThreads]);

  // 抽屉内分页保持阅读锚点，新回复贴底
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = drawerFeedRef.current;
    if (!el || !im.drawerThread) return;
    if (drawerScrollAnchorRef.current) {
      const { height, top } = drawerScrollAnchorRef.current;
      drawerScrollAnchorRef.current = null;
      const delta: number = el.scrollHeight - height;
      if (delta > 0) el.scrollTop = top + delta;
      drawerPrevCountRef.current = im.drawerMessages.length;
      return;
    }
    const prevCount: number = drawerPrevCountRef.current;
    drawerPrevCountRef.current = im.drawerMessages.length;
    if (im.drawerMessages.length > prevCount) {
      const nearBottom: boolean = prevCount === 0 || el.scrollHeight - el.clientHeight - el.scrollTop < 140;
      if (nearBottom) el.scrollTop = el.scrollHeight;
    }
  }, [im.drawerMessages, im.drawerThread]);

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

  const enqueueFilesTo = useCallback(
    async (targetAtts: ReturnType<typeof useAttachments>, incoming: FileList | File[]): Promise<void> => {
      if (!canSendImage && !canSendFile) return;
      const rawList: File[] = Array.from(incoming);
      if (!rawList.length) return;
      const prepared: File[] = await prepareImFiles(rawList);
      const accepted: File[] = [];
      const blocked: string[] = [];
      for (const f of prepared) {
        const isImg: boolean = f.type.startsWith('image/') && f.type !== 'image/svg+xml';
        if (isImg && !canSendImage && !canSendFile) {
          blocked.push(`${f.name}（当前插件不支持发图片）`);
          continue;
        }
        if (!isImg && !canSendFile) {
          blocked.push(`${f.name}（当前插件仅支持发图片）`);
          continue;
        }
        accepted.push(f);
      }
      if (blocked.length) toast.error(blocked[0]);
      if (!accepted.length) return;
      const warn: string = targetAtts.add(accepted);
      if (warn) toast.error(warn);
    },
    [canSendFile, canSendImage],
  );

  const enqueueOutboundFiles = useCallback(
    async (incoming: FileList | File[]): Promise<void> => enqueueFilesTo(atts, incoming),
    [atts, enqueueFilesTo],
  );

  const enqueueDrawerFiles = useCallback(
    async (incoming: FileList | File[]): Promise<void> => enqueueFilesTo(drawerAtts, incoming),
    [drawerAtts, enqueueFilesTo],
  );

  const hasReadyFiles: boolean = atts.files.length > 0;
  const canSubmitNow: boolean =
    canSend
    && atts.ready
    && (
      (canSendText && Boolean(composerText.trim() || (im.isTopicMode && topicTitle.trim())))
      || hasReadyFiles
    );

  const handleSend = useCallback((): void => {
    if (!canSubmitNow) return;
    const text: string = canSendText ? composerText.trim() : '';
    const title: string = im.isTopicMode && canSendText ? topicTitle.trim() : '';
    const files: SayFile[] = [...atts.files];
    const mentions: PluginImMention[] = [...selectedMentions];
    if (!text && !title && !files.length) return;
    closeMentionPopup();
    // 立刻清空输入与附件并交由按会话队列发送，允许用户连续输入发送下一条
    setComposerText('');
    setSelectedMentions([]);
    atts.clear();
    if (draftKey !== 'none') draftsRef.current.delete(draftKey);
    if (im.isTopicMode) {
      setTopicTitle('');
      setTopicComposerOpen(false);
      void im.createTopic(title, text, mentions, files);
      return;
    }
    void im.sendMessage(text, mentions, files);
    if (desktop) composerRef.current?.focus();
  }, [atts, canSendText, canSubmitNow, closeMentionPopup, composerText, desktop, draftKey, im, selectedMentions, topicTitle]);

  const canDrawerSubmitNow: boolean =
    canSend
    && canReply
    && drawerAtts.ready
    && ((canSendText && Boolean(drawerText.trim())) || drawerAtts.files.length > 0);

  const handleDrawerSend = useCallback((): void => {
    if (!canDrawerSubmitNow || !im.drawerThread) return;
    const text: string = canSendText ? drawerText.trim() : '';
    const files: SayFile[] = [...drawerAtts.files];
    if (!text && !files.length) return;
    setDrawerText('');
    drawerAtts.clear();
    void im.sendDrawerReply(text, [], files, drawerSyncToChat);
    if (desktop) drawerTaRef.current?.focus();
  }, [canDrawerSubmitNow, canSendText, desktop, drawerAtts, drawerSyncToChat, drawerText, im]);

  const openDrawerFor = useCallback(
    (target: ImOpenThreadTarget, previews: readonly ImThreadPreviewReply[] = [], focusInput = false): void => {
      drawerFocusWantedRef.current = focusInput;
      im.openTopicDrawer(target, previews);
    },
    [im],
  );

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
    if (im.isTopicMode && e.key === 'Escape' && !composerText.trim() && !topicTitle.trim() && atts.items.length === 0) {
      e.preventDefault();
      setTopicComposerOpen(false);
      return;
    }
    if (desktop && e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  };

  const onComposerPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    if (!canSendImage && !canSendFile) return;
    const files: File[] = [];
    for (const item of Array.from(e.clipboardData?.items ?? [])) {
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
    if (!files.length) return;
    e.preventDefault();
    void enqueueOutboundFiles(files);
  };

  const onPaneDragEnter = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    if (!Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setDragActive(true);
  };

  const onPaneDragOver = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    if (!Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
  };

  const onPaneDragLeave = (e: React.DragEvent<HTMLElement>): void => {
    if (!dragActive) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDragActive(false);
  };

  const onPaneDrop = (e: React.DragEvent<HTMLElement>): void => {
    if (!canSendImage && !canSendFile) return;
    e.preventDefault();
    dragDepthRef.current = 0;
    setDragActive(false);
    if (e.dataTransfer.files?.length) {
      void enqueueOutboundFiles(e.dataTransfer.files);
    }
  };

  const onFeedScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el: HTMLDivElement = e.currentTarget;
    const atBottom: boolean = el.scrollHeight - el.clientHeight - el.scrollTop < 80;
    im.setReadingAtBottom(atBottom);
    if (im.isTopicMode) {
      if (el.scrollTop < 64 && im.topicsHasMore && !im.topicsLoadingOlder && !im.topicsLoading) {
        prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
        void im.loadOlderTopics();
      }
      return;
    }
    if (el.scrollTop < 64 && im.messagesHasMore && !im.loadingOlder && !im.messagesLoading) {
      prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
      void im.loadOlderMessages();
    }
  };

  const onDrawerScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el: HTMLDivElement = e.currentTarget;
    if (el.scrollTop < 64 && im.drawerHasMore && !im.drawerLoadingOlder && !im.drawerLoading) {
      drawerScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
      void im.loadOlderDrawerMessages();
    }
  };

  const jumpToMessage = useCallback((msgId: string): void => {
    const feed = feedRef.current;
    if (!feed || !msgId) return;
    const nodes = feed.querySelectorAll<HTMLElement>('[data-msg-id]');
    let target: HTMLElement | null = null;
    for (const node of Array.from(nodes)) {
      if (node.dataset.msgId === msgId) {
        target = node;
        break;
      }
    }
    if (!target) {
      toast('原消息不在当前已加载记录中，可向上翻页查看');
      return;
    }
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setFlashMsgId(msgId);
    window.setTimeout(() => {
      setFlashMsgId((cur) => (cur === msgId ? '' : cur));
    }, 1500);
  }, []);

  const copyMessageText = useCallback((m: ImMessage): void => {
    const parts: string[] = [];
    if (m.card?.header?.title) parts.push(m.card.header.title);
    if (m.text.trim()) parts.push(m.text.trim());
    else if (m.summaryCard?.title) parts.push(m.summaryCard.title);
    else if (m.attachments.length) parts.push(m.attachments.map((a) => a.name || a.summary).join('\n'));
    const body = parts.join('\n').trim();
    if (!body) return;
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(body).then(
        () => toast.success('已复制消息'),
        () => toast.error('复制失败，请手动选中复制'),
      );
    }
  }, []);

  const triggerFileDownload = useCallback(
    async (chatId: string, msgId: string, att: { resourceKey?: string; name?: string }): Promise<void> => {
      const key = `${msgId}:${att.resourceKey ?? att.name ?? ''}`;
      if (downloadingKey === key) return;
      setDownloadingKey(key);
      try {
        const res = await im.downloadMediaFile(chatId, msgId, att);
        if (!res.ok) toast.error(res.reason || '文件下载失败');
      } finally {
        setDownloadingKey((cur) => (cur === key ? '' : cur));
      }
    },
    [downloadingKey, im],
  );

  const activeChatTitle: string = im.draftDm?.title || im.selectedChat?.title || app.title;
  const activeChatSubtitle: string = im.draftDm
    ? [im.draftDm.subtitle, '新私聊'].filter(Boolean).join(' · ')
    : im.selectedChat?.chatType === 'topic'
      ? ['话题群', im.selectedChat.memberCount ? `${im.selectedChat.memberCount} 人` : ''].filter(Boolean).join(' · ')
      : im.selectedChat?.memberCount && im.selectedChat.chatType !== 'dm'
        ? `${im.selectedChat.memberCount} 人`
        : '';
  const activeOpenUrl: string | null = im.draftDm?.openUrl || im.selectedChat?.openUrl || app.externalUrl;

  // 转给管家 / 开新话题：严格只预填草稿，绝不自动发送
  const prefillToButler = (msg: ImMessage): void => {
    const quote: string = formatImMessageDraft({
      appTitle: app.shortTitle || app.title,
      chatTitle: activeChatTitle,
      senderName: msg.sender.name,
      text: msg.text || msg.card?.header?.title || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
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
      text: msg.text || msg.card?.header?.title || msg.attachments.map((a: ImAttachment) => a.summary).join('；'),
      openUrl: msg.openUrl || activeOpenUrl,
    });
    setDraft(NEW_TOPIC_DRAFT_KEY, withQuote(quote, getDraft(NEW_TOPIC_DRAFT_KEY)));
    void navigate('/new');
    toast.success('已预填至新话题草稿，补充后即可开始任务');
  };

  const isSearching: boolean = im.searchQuery.trim().length > 0;
  const extraSearchChats: ImChatSummary[] = useMemo(() => {
    if (!isSearching) return [];
    const localIds = new Set<string>(im.localSearchChats.map((c: ImChatSummary) => c.chatId));
    return im.searchChats.filter((c: ImChatSummary) => !localIds.has(c.chatId));
  }, [im.localSearchChats, im.searchChats, isSearching]);

  const searchNavItems: SearchNavItem[] = useMemo(() => {
    if (!isSearching) return [];
    const items: SearchNavItem[] = [];
    for (const c of im.localSearchChats) items.push({ kind: 'chat', key: `local:${c.chatId}`, chat: c });
    for (const ct of im.searchContacts) items.push({ kind: 'contact', key: `contact:${ct.contactId}`, contact: ct });
    for (const c of extraSearchChats) items.push({ kind: 'chat', key: `chat:${c.chatId}`, chat: c });
    for (const hit of im.searchMessages) items.push({ kind: 'message', key: `msg:${hit.chatId}:${hit.msgId}`, hit });
    return items;
  }, [extraSearchChats, im.localSearchChats, im.searchContacts, im.searchMessages, isSearching]);

  // 每次关键词变化重置选中行，确保回车不会误打开上一个词的旧条目
  useEffect(() => {
    setSearchActiveIdx(0);
  }, [im.searchQuery]);

  const openSearchNavItem = useCallback(
    (item: SearchNavItem): void => {
      if (item.kind === 'chat') {
        im.selectChat(item.chat.chatId, item.chat);
      } else if (item.kind === 'message') {
        const hit = item.hit;
        const existing =
          im.chats.find((c: ImChatSummary) => c.chatId === hit.chatId)
          || im.pinned.find((c: ImChatSummary) => c.chatId === hit.chatId);
        const hint: ImChatSummary = existing ?? {
          chatId: hit.chatId,
          chatType: hit.chatType,
          title: hit.chatTitle,
          subtitle: '',
          avatarFallback: hit.chatAvatarFallback,
          avatarKey: hit.chatAvatarKey,
          mention: 'none',
          lastSenderName: hit.senderName,
          peerId: '',
          peerKind: '',
          muted: false,
          external: false,
          unreadHint: 'none',
          unreadCount: 0,
          lastSnippet: hit.snippet,
          lastTs: hit.createdAt,
          dirty: false,
          openUrl: hit.openUrl,
        };
        im.selectChat(hit.chatId, hint);
      } else {
        void im.openContactDm(item.contact);
      }
      im.clearSearch();
    },
    [im],
  );

  const showDrawer: boolean = Boolean(im.drawerThread && hasActivePane);
  const showListPane: boolean = !singlePane || !hasActivePane;
  const showMainWrap: boolean = !singlePane || hasActivePane;
  const showChatPane: boolean = !singlePane || (hasActivePane && !showDrawer);
  const displayRows: ImDisplayRow[] = useMemo(() => groupDisplayMessages(im.messages), [im.messages]);

  const renderMessageRichBody = (
    m: ImMessage,
    opts: { clampLong?: boolean; expanded?: boolean; onToggleExpand?: () => void; omitTitle?: string } = {},
  ): React.ReactNode => {
    const hasRichCard: boolean = Boolean(!m.deleted && m.card);
    const hasSummaryCard: boolean = Boolean(!m.deleted && !m.card && m.summaryCard);
    const rawText: string =
      opts.omitTitle && m.text.trim() === opts.omitTitle.trim() ? '' : m.text;
    const hideText: boolean = !rawText || isAttachmentPlaceholder(rawText, m.attachments);
    const segments = hideText ? [] : splitMessageSegments(rawText, m.mentions);
    const localImgFiles: SayFile[] = (m.localFiles ?? []).filter((f: SayFile) => f.mime.startsWith('image/'));
    const isLong: boolean = Boolean(
      opts.clampLong && !hideText && (rawText.length > 420 || rawText.split('\n').length > 10),
    );
    return (
      <>
        {hasRichCard && m.card ? (
          <ImCardView
            card={m.card}
            openUrl={m.openUrl || activeOpenUrl}
            openExternalLabel={app.openExternalLabel}
            renderImage={
              canSeeImages && im.selectedChatId
                ? (blk: Extract<ImCardBlock, { type: 'image' }>) =>
                    blk.resourceKey ? (
                      <ChatImage
                        att={{
                          kind: 'image',
                          name: blk.alt || '图片',
                          summary: blk.alt || '[图片]',
                          resourceKey: blk.resourceKey,
                        }}
                        chatId={im.selectedChatId}
                        msgId={m.msgId}
                        aspectRatio={blk.aspectRatio}
                        fetchMedia={im.fetchMedia}
                      />
                    ) : null
                : undefined
            }
            renderFile={(blk: Extract<ImCardBlock, { type: 'file' }>) => {
              const dlKey = `${m.msgId}:${blk.resourceKey ?? blk.name}`;
              return (
                <AttachmentCard
                  att={{
                    kind: 'file',
                    name: blk.name,
                    summary: blk.summary || blk.name,
                    sizeBytes: blk.sizeBytes,
                    resourceKey: blk.resourceKey,
                  }}
                  canDownload={Boolean(canDownloadFiles && blk.resourceKey && im.selectedChatId)}
                  downloading={downloadingKey === dlKey}
                  onDownload={() => {
                    if (im.selectedChatId && blk.resourceKey) {
                      void triggerFileDownload(im.selectedChatId, m.msgId, blk);
                    }
                  }}
                />
              );
            }}
          />
        ) : null}

        {hasSummaryCard && m.summaryCard ? <ImSummaryCardView card={m.summaryCard} /> : null}

        {m.deleted ? (
          <p className="im-msg-text">（该消息已撤回或删除）</p>
        ) : !hasRichCard && !hasSummaryCard && !hideText ? (
          <>
            <p className={`im-msg-text${isLong && !opts.expanded ? ' im-topic-text is-clamped' : ''}`}>
              {segments.map((seg, idx: number) =>
                seg.kind === 'mention' ? (
                  <span key={idx} className="im-at-chip">
                    {seg.text}
                  </span>
                ) : seg.kind === 'url' && seg.href ? (
                  <a
                    key={idx}
                    href={seg.href}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="im-msg-link"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {seg.text}
                  </a>
                ) : (
                  <React.Fragment key={idx}>{seg.text}</React.Fragment>
                ),
              )}
            </p>
            {isLong && opts.onToggleExpand ? (
              <button
                type="button"
                className="im-topic-expand"
                onClick={(e) => {
                  e.stopPropagation();
                  opts.onToggleExpand?.();
                }}
              >
                {opts.expanded ? '收起' : '展开全文'}
              </button>
            ) : null}
          </>
        ) : null}

        {m.localStatus && localImgFiles.length > 0 ? (
          <div className="im-att-list">
            <div className="im-local-imgs">
              {localImgFiles.map((f: SayFile) => {
                const loc = localImage(f.id);
                return loc ? (
                  <img key={f.id} src={loc.src} alt={f.name} className="im-local-img" />
                ) : (
                  <AttachmentCard
                    key={f.id}
                    att={{ kind: 'image', name: f.name, sizeBytes: f.size, summary: f.name }}
                  />
                );
              })}
            </div>
          </div>
        ) : null}

        {m.attachments.length > 0 && !(m.localStatus && localImgFiles.length === m.attachments.length) ? (
          <div className="im-att-list">
            {m.attachments.map((att: ImAttachment, aIdx: number) => {
              if (m.localStatus && att.kind === 'image' && localImgFiles.length > 0) return null;
              if (canSeeImages && att.resourceKey && isImageKind(att) && im.selectedChatId) {
                return (
                  <ChatImage
                    key={`${att.resourceKey}-${aIdx}`}
                    att={att}
                    chatId={im.selectedChatId}
                    msgId={m.msgId}
                    fetchMedia={im.fetchMedia}
                  />
                );
              }
              const dlKey = `${m.msgId}:${att.resourceKey ?? att.name}`;
              const downloadable: boolean = Boolean(
                canDownloadFiles && att.kind === 'file' && att.resourceKey && im.selectedChatId,
              );
              return (
                <AttachmentCard
                  key={aIdx}
                  att={att}
                  canDownload={downloadable}
                  downloading={downloadingKey === dlKey}
                  onDownload={
                    downloadable
                      ? () => void triggerFileDownload(im.selectedChatId, m.msgId, att)
                      : undefined
                  }
                />
              );
            })}
          </div>
        ) : null}
      </>
    );
  };

  const renderChatRow = (
    c: ImChatSummary,
    opts: { highlight?: string; activeNav?: boolean; navIdx?: number; fromSearch?: boolean } = {},
  ): React.ReactNode => {
    const isOn: boolean = !im.draftDm && im.selectedChatId === c.chatId;
    const timeText: string = listWhen(c.lastTs);
    const count: number = c.unreadHint === 'count' ? c.unreadCount : 0;
    const snip: string = chatPreview(c);
    return (
      <button
        key={opts.fromSearch ? `s:${c.chatId}` : c.chatId}
        type="button"
        className={`im-chat-row${isOn ? ' on' : ''}${opts.activeNav ? ' is-nav-active' : ''}`}
        data-testid={`im-chat-row-${c.chatId}`}
        data-search-idx={opts.navIdx}
        onMouseEnter={opts.navIdx !== undefined ? () => setSearchActiveIdx(opts.navIdx as number) : undefined}
        onClick={() => {
          im.selectChat(c.chatId, c);
          if (opts.fromSearch) im.clearSearch();
        }}
      >
        <ImAvatar scope={im.cacheScope} avatarKey={c.avatarKey} fallback={c.avatarFallback} tone={avatarToneIndex(c.chatId)}>
          <UnreadMark
            count={count}
            dot={c.dirty || c.unreadHint === 'dot'}
            muted={c.muted}
            localHint={canLocalMarkRead}
          />
        </ImAvatar>
        <div className="im-chat-meta">
          <div className="im-chat-top">
            <span className="im-chat-name">
              {opts.highlight ? <HighlightText text={c.title} query={opts.highlight} /> : c.title}
            </span>
            {c.chatType === 'topic' ? (
              <span className="im-mini-tag is-topic short" data-testid="im-topic-tag">
                话题
              </span>
            ) : null}
            {c.external ? <span className="im-mini-tag short">外部</span> : null}
            {c.peerKind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
            {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
          </div>
          <div className="im-chat-sub">
            <span className="im-chat-snip">
              {c.mention !== 'none' ? <span className="im-at-mark">{c.mention === 'all' ? '[@所有人]' : '[有人@我]'}</span> : null}
              {opts.highlight && snip ? <HighlightText text={snip} query={opts.highlight} /> : snip}
            </span>
            {c.muted ? <BellOff className="im-mute-ic" aria-label="消息免打扰" /> : null}
          </div>
        </div>
      </button>
    );
  };

  const renderFolderRow = (f: ImFolder): React.ReactNode => {
    const words = folderPreview(f);
    const timeText: string = listWhen(f.lastTs);
    return (
      <button
        key={`folder:${f.folderId}`}
        type="button"
        className="im-chat-row is-folder"
        data-testid={`im-folder-row-${f.folderId}`}
        onClick={() => im.enterFolder(f)}
      >
        <ImAvatar scope={im.cacheScope} avatarKey={f.avatarKey} fallback={<Inbox />} tone={0} extra="is-folder">
          <UnreadMark count={f.unreadHint === 'count' ? f.unreadCount : 0} dot={f.unreadHint === 'dot'} muted />
        </ImAvatar>
        <div className="im-chat-meta">
          <div className="im-chat-top">
            <span className="im-chat-name">{f.title}</span>
            {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
          </div>
          <div className="im-chat-sub">
            <span className="im-chat-snip">
              {words.mention ? <span className="im-at-mark">{words.mention}</span> : null}
              {words.rest}
            </span>
          </div>
        </div>
      </button>
    );
  };

  const showFolders: boolean = !im.openFolder && im.filter === 'all';
  const foldersAt: Map<string, ImFolder[]> = useMemo(() => {
    const at = new Map<string, ImFolder[]>();
    for (const f of im.folders) at.set(f.afterChatId, [...(at.get(f.afterChatId) ?? []), f]);
    return at;
  }, [im.folders]);
  const showPinned: boolean = !im.openFolder && im.filter === 'all' && im.pinned.length > 0;
  const filterTabs = FILTER_TABS.filter((tb) => !tb.cap || app.capabilities[tb.cap]);

  const localNavBase = 0;
  const contactNavBase: number = im.localSearchChats.length;
  const extraChatNavBase: number = contactNavBase + im.searchContacts.length;
  const messageNavBase: number = extraChatNavBase + extraSearchChats.length;

  return (
    <div
      ref={shellRef}
      className={`im-shell${hasActivePane ? ' has-chat' : ''}${narrowPane ? ' is-narrow' : ''}`}
      data-testid="im-chat-app"
      data-plugin-id={app.pluginId}
      data-entry-id={app.entryId}
    >
      {/* 左栏：会话列表与 0 ms 本地优先搜索 */}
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
              </div>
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
                placeholder="搜索人、群或消息"
                aria-label="搜索人、群或消息"
                data-testid="im-search-input"
                onCompositionStart={() => { searchComposingRef.current = true; }}
                onCompositionEnd={() => { searchComposingRef.current = false; }}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => im.setSearchQuery(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.nativeEvent.isComposing || searchComposingRef.current || e.keyCode === 229) return;
                  if (e.key === 'ArrowDown' && searchNavItems.length > 0) {
                    e.preventDefault();
                    setSearchActiveIdx((i: number) => (i + 1) % searchNavItems.length);
                    return;
                  }
                  if (e.key === 'ArrowUp' && searchNavItems.length > 0) {
                    e.preventDefault();
                    setSearchActiveIdx((i: number) => (i - 1 + searchNavItems.length) % searchNavItems.length);
                    return;
                  }
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    const picked = searchNavItems[Math.min(searchActiveIdx, searchNavItems.length - 1)];
                    if (picked) openSearchNavItem(picked);
                    else im.triggerRemoteSearch();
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

            {!isSearching && im.openFolder ? (
              <div className="im-folder-hd" data-testid="im-folder-hd">
                <button type="button" className="im-ico-btn" aria-label="回到会话列表" data-testid="im-folder-back" onClick={im.leaveFolder}>
                  <ArrowLeft aria-hidden="true" />
                </button>
                <span className="im-folder-title">{im.openFolder.title}</span>
              </div>
            ) : !isSearching ? (
              <div className="im-seg-tabs" role="tablist" aria-label="会话筛选" data-testid="im-filter-tabs">
                {filterTabs.map((tb) => {
                  const on: boolean = im.filter === tb.key;
                  const tabCnt: number =
                    tb.key === 'unread' ? im.unreadChatsCount : tb.key === 'mention' ? im.mentionChatsCount : 0;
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
                      <span>{tb.label}</span>
                      {tabCnt > 0 ? <span className="im-seg-num short">{tabCnt > 99 ? '99+' : tabCnt}</span> : null}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </header>

          {im.permError && singlePane ? (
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

          <div ref={listScrollRef} className="im-list-scroll" data-testid="im-list-scroll">
            {isSearching ? (
              <>
                {im.localSearchChats.length > 0 ? (
                  <>
                    <div className="im-sec-label">
                      <span>已有会话</span>
                      <span className="im-sec-cnt short">{im.localSearchChats.length}</span>
                    </div>
                    {im.localSearchChats.map((c: ImChatSummary, idx: number) =>
                      renderChatRow(c, {
                        highlight: im.searchQuery,
                        activeNav: searchActiveIdx === localNavBase + idx,
                        navIdx: localNavBase + idx,
                        fromSearch: true,
                      }),
                    )}
                  </>
                ) : null}

                <div className="im-sec-label">
                  <span>联系人（发起私聊）</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : im.searchContacts.length}</span>
                </div>
                {im.searchContacts.length > 0 ? (
                  im.searchContacts.map((ct: ImContact, idx: number) => {
                    const navIdx: number = contactNavBase + idx;
                    return (
                      <button
                        key={ct.contactId}
                        type="button"
                        className={`im-chat-row${searchActiveIdx === navIdx ? ' is-nav-active' : ''}`}
                        data-testid={`im-contact-row-${ct.contactId}`}
                        data-search-idx={navIdx}
                        onMouseEnter={() => setSearchActiveIdx(navIdx)}
                        onClick={() => {
                          void im.openContactDm(ct);
                          im.clearSearch();
                        }}
                      >
                        <ImAvatar scope={im.cacheScope} avatarKey={ct.avatarKey} fallback={ct.avatarFallback} tone={avatarToneIndex(ct.contactId)} />
                        <div className="im-chat-meta">
                          <div className="im-chat-top">
                            <span className="im-chat-name">
                              <HighlightText text={ct.name} query={im.searchQuery} />
                            </span>
                            <span className={`im-mini-tag short${ct.hasChatted ? '' : ' is-accent'}`}>
                              {ct.hasChatted ? '已聊过' : '发起私聊'}
                            </span>
                          </div>
                          <div className="im-chat-sub">
                            <span className="im-chat-snip">
                              <HighlightText
                                text={ct.subtitle || (ct.kind === 'bot' ? '机器人 / 应用' : '联系人')}
                                query={im.searchQuery}
                              />
                            </span>
                          </div>
                        </div>
                      </button>
                    );
                  })
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading ? '正在检索联系人…' : '没找到这个人，换个关键词或按回车再搜一次'}
                  </p>
                )}

                <div className="im-sec-label">
                  <span>更多群聊与会话</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : extraSearchChats.length}</span>
                </div>
                {extraSearchChats.length > 0 ? (
                  extraSearchChats.map((c: ImChatSummary, idx: number) =>
                    renderChatRow(c, {
                      highlight: im.searchQuery,
                      activeNav: searchActiveIdx === extraChatNavBase + idx,
                      navIdx: extraChatNavBase + idx,
                      fromSearch: true,
                    }),
                  )
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading
                      ? '正在检索更多群聊…'
                      : im.localSearchChats.length > 0
                        ? '没有更多匹配结果'
                        : '没有找到匹配的群聊，换个关键词或按回车再试'}
                  </p>
                )}

                <div className="im-sec-label">
                  <span>聊天记录</span>
                  <span className="im-sec-cnt short">{im.searchLoading ? '搜索中…' : im.searchMessages.length}</span>
                </div>
                {im.searchMessages.length > 0 ? (
                  im.searchMessages.map((hit: ImSearchMessageHit, idx: number) => {
                    const navIdx: number = messageNavBase + idx;
                    const timeText: string = listWhen(hit.createdAt);
                    const preview: string = hit.senderName ? `${hit.senderName}：${hit.snippet}` : hit.snippet;
                    const knownChat =
                      im.chats.find((c: ImChatSummary) => c.chatId === hit.chatId)
                      || im.pinned.find((c: ImChatSummary) => c.chatId === hit.chatId);
                    return (
                      <button
                        key={`msg:${hit.chatId}:${hit.msgId}`}
                        type="button"
                        className={`im-chat-row${searchActiveIdx === navIdx ? ' is-nav-active' : ''}`}
                        data-testid={`im-search-msg-row-${hit.msgId}`}
                        data-search-idx={navIdx}
                        onMouseEnter={() => setSearchActiveIdx(navIdx)}
                        onClick={() => openSearchNavItem({ kind: 'message', key: `msg:${hit.chatId}:${hit.msgId}`, hit })}
                      >
                        <ImAvatar
                          scope={im.cacheScope}
                          avatarKey={knownChat?.avatarKey || hit.chatAvatarKey}
                          fallback={knownChat?.avatarFallback || hit.chatAvatarFallback}
                          tone={avatarToneIndex(hit.chatId)}
                        />
                        <div className="im-chat-meta">
                          <div className="im-chat-top">
                            <span className="im-chat-name">
                              <HighlightText text={hit.chatTitle} query={im.searchQuery} />
                            </span>
                            {timeText ? <span className="im-time-tag short">{timeText}</span> : null}
                          </div>
                          <div className="im-chat-sub">
                            <span className="im-chat-snip">
                              <HighlightText text={preview} query={im.searchQuery} />
                            </span>
                          </div>
                        </div>
                      </button>
                    );
                  })
                ) : (
                  <p className="im-list-hint">
                    {im.searchLoading ? '正在检索聊天记录…' : '没有匹配的消息正文'}
                  </p>
                )}

                {im.searchIndexNotice ? (
                  <p className="im-index-note" data-testid="im-search-delay-note">
                    {im.searchIndexNotice}
                  </p>
                ) : null}

                {desktop && searchNavItems.length > 0 ? (
                  <div className="im-search-foot" aria-hidden="true">
                    ↑↓ 选择 · ↵ 打开 · Esc 关闭
                  </div>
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
            ) : im.visibleChats.length === 0 && !(showFolders && im.folders.length) ? (
              <div className="im-empty-box">
                <p>
                  {im.filter === 'unread'
                    ? '当前没有未读会话'
                    : im.openFolder
                      ? '这里面还没有会话'
                      : '这里还没有会话'}
                </p>
                {im.filter === 'unread' ? (
                  <button
                    type="button"
                    className="btn sm"
                    data-testid="im-unread-back-all"
                    onClick={() => im.setFilter('all')}
                  >
                    切回全部
                  </button>
                ) : (
                  <span>可以在上方搜联系人发起私聊，或者搜群名。</span>
                )}
              </div>
            ) : (
              <>
                {showPinned ? (
                  <ImPinGrid
                    pinned={im.pinned}
                    pinnedTotal={im.pinnedTotal}
                    selectedChatId={im.selectedChatId}
                    hasDraftDm={Boolean(im.draftDm)}
                    localMarkRead={canLocalMarkRead}
                    cacheScope={im.cacheScope}
                    onSelect={(c) => im.selectChat(c.chatId, c)}
                  />
                ) : null}
                {showFolders ? (foldersAt.get('') ?? []).map(renderFolderRow) : null}
                {im.visibleChats.map((c: ImChatSummary) => (
                  <React.Fragment key={c.chatId}>
                    {renderChatRow(c)}
                    {showFolders ? (foldersAt.get(c.chatId) ?? []).map(renderFolderRow) : null}
                  </React.Fragment>
                ))}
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

      {/* 右栏：主消息/话题区 + 统一话题详情抽屉 */}
      {showMainWrap ? (
        <div className={`im-main-wrap${showDrawer ? ' has-drawer' : ''}`}>
          {showChatPane ? (
            <section
              className="im-chat-pane"
              aria-label="聊天内容"
              data-testid="im-chat-pane"
              onDragEnter={onPaneDragEnter}
              onDragOver={onPaneDragOver}
              onDragLeave={onPaneDragLeave}
              onDrop={onPaneDrop}
            >
              {dragActive && hasActivePane && (canSendImage || canSendFile) ? (
                <div className="im-drop-overlay" data-testid="im-drop-overlay">
                  <div className="im-drop-card">
                    <Paperclip aria-hidden="true" />
                    <span>松开即可添加到输入框（最多 9 个，单个 ≤ 20 MB）</span>
                  </div>
                </div>
              ) : null}

              {!hasActivePane ? (
                <div className="im-empty-pane">
                  <p className="im-empty-pane-title">选一个会话看消息</p>
                </div>
              ) : (
                <>
                  <header className="im-chat-hdr">
                    <div className="im-chat-hdr-l">
                      {singlePane ? (
                        <button
                          type="button"
                          className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                          aria-label="返回会话列表"
                          data-testid="im-mobile-back-list"
                          onClick={im.clearSelection}
                        >
                          <ArrowLeft aria-hidden="true" />
                        </button>
                      ) : null}
                      <ImAvatar
                        scope={im.cacheScope}
                        avatarKey={im.selectedChat?.avatarKey ?? ''}
                        fallback={im.selectedChat?.avatarFallback || (activeChatTitle ? Array.from(activeChatTitle)[0] : '?')}
                        tone={avatarToneIndex(im.selectedChatId || im.draftDm?.title || 'dm')}
                      />
                      <div className="im-chat-hdr-txt">
                        <h2 className="im-chat-hdr-title" data-testid="im-chat-title">{activeChatTitle}</h2>
                        {activeChatSubtitle ? <span className="im-chat-hdr-sub">{activeChatSubtitle}</span> : null}
                      </div>
                    </div>
                    <div className="im-chat-hdr-r">
                      {desktop && canMentions ? (
                        <button
                          type="button"
                          className="im-hdr-btn"
                          data-testid="im-hdr-mention-btn"
                          onClick={() => {
                            if (im.isTopicMode && !topicComposerOpen) setTopicComposerOpen(true);
                            window.requestAnimationFrame(() => openMentionPopup(true));
                          }}
                        >
                          <Users aria-hidden="true" />
                          <span>@ 群成员</span>
                        </button>
                      ) : null}
                      {im.selectedChatId ? (
                        <button
                          type="button"
                          className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                          aria-label="刷新当前会话"
                          title="刷新当前会话"
                          disabled={im.isTopicMode ? im.topicsLoading : im.messagesLoading}
                          onClick={() => void im.refreshActiveChat()}
                        >
                          <RefreshCw
                            className={(im.isTopicMode ? im.topicsLoading : im.messagesLoading) ? 'im-spin' : undefined}
                            aria-hidden="true"
                          />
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
                              还缺这些权限：{im.permError.missingScopes.join('、')}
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

                  {/* 消息流 / 话题群卡片流 */}
                  <div
                    ref={feedRef}
                    className={`im-msg-feed${im.isTopicMode ? ' is-topic' : ''}`}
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
                    ) : im.isTopicMode ? (
                      im.topicsError && !im.topicThreads.length ? (
                        <div className="im-empty-box" role="alert">
                          <p>{im.topicsError}</p>
                          <button type="button" className="btn sm" onClick={() => void im.refreshActiveChat()}>
                            重新加载
                          </button>
                        </div>
                      ) : im.topicsLoading && !im.topicThreads.length ? (
                        <>
                          {[0, 1, 2].map((sk) => (
                            <div key={sk} className="im-topic-skel" role="status" aria-label="正在加载话题">
                              <span className="im-topic-skel-av" />
                              <div className="im-topic-skel-card">
                                <span className="im-skel-bar short" />
                                <span className="im-skel-bar" />
                                <span className="im-skel-bar mid" />
                              </div>
                            </div>
                          ))}
                        </>
                      ) : (
                        <>
                          {im.topicsError && im.topicThreads.length > 0 ? (
                            <div className="im-inline-err" role="alert">
                              <span>{im.topicsError}</span>
                              <button type="button" className="im-send-act" onClick={() => void im.refreshActiveChat()}>
                                <RefreshCw aria-hidden="true" />
                                <span>重试</span>
                              </button>
                            </div>
                          ) : null}

                          {im.topicsHasMore ? (
                            <div className="im-older-wrap">
                              <button
                                type="button"
                                className="im-older-btn"
                                disabled={im.topicsLoadingOlder}
                                data-testid="im-load-older-topics"
                                onClick={() => {
                                  const el: HTMLDivElement | null = feedRef.current;
                                  if (el) prevScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                                  void im.loadOlderTopics();
                                }}
                              >
                                {im.topicsLoadingOlder ? '正在加载更早话题…' : '加载更早话题'}
                              </button>
                            </div>
                          ) : null}

                          {im.topicSystemNotices.map((n: ImSystemNotice) => (
                            <div className="im-sys-row" key={n.msgId} data-testid="im-sys-row" role="note">
                              <span className="im-sys-note">
                                <span>{n.text}</span>
                                {(n.foldedCount ?? 1) > 1 ? (
                                  <span className="im-sys-num short">· 折叠 {n.foldedCount} 条</span>
                                ) : null}
                              </span>
                            </div>
                          ))}

                          {im.topicThreads.length === 0 ? (
                            <div className="im-empty-box">
                              <p>这个话题群还没有话题</p>
                              {canSend ? (
                                <button
                                  type="button"
                                  className="im-new-topic-btn"
                                  onClick={() => {
                                    setTopicComposerOpen(true);
                                    window.requestAnimationFrame(() => topicTitleRef.current?.focus());
                                  }}
                                >
                                  <Plus aria-hidden="true" />
                                  <span>新建话题</span>
                                </button>
                              ) : (
                                <span>这里只能看话题。</span>
                              )}
                            </div>
                          ) : (
                            im.topicThreads.map((t: ImThreadSummary, tIdx: number) => {
                              const prevT: ImThreadSummary | undefined = tIdx > 0 ? im.topicThreads[tIdx - 1] : undefined;
                              const curTs = t.rootMessage.createdAt || t.rankTs;
                              const prevTs = prevT ? prevT.rootMessage.createdAt || prevT.rankTs : '';
                              const curDay: string = messageDayKey(curTs);
                              const prevDay: string = prevTs ? messageDayKey(prevTs) : '';
                              const showDateDiv: boolean = Boolean(curDay && curDay !== prevDay);
                              const root: ImMessage = t.rootMessage;
                              const when: string = formatImClock(curTs);
                              const isActive: boolean = im.drawerThread?.threadId === t.threadId;
                              const previews: ImThreadPreviewReply[] = t.previewReplies.slice(-5);
                              const hiddenReplies: number = Math.max(0, t.replyCount - previews.length);
                              const openThisDrawer = (focusInput: boolean): void => {
                                if (!im.selectedChatId) return;
                                openDrawerFor(
                                  {
                                    chatId: im.selectedChatId,
                                    threadId: t.threadId,
                                    rootMsgId: t.rootMsgId || root.msgId,
                                    topicTitle: t.topicTitle,
                                    rootMessage: root,
                                    replyCount: t.replyCount,
                                    isNormalGroupThread: false,
                                  },
                                  previews,
                                  focusInput,
                                );
                              };

                              return (
                                <React.Fragment key={t.threadId}>
                                  {showDateDiv ? (
                                    <div className="im-date-div" data-testid="im-date-div">
                                      <span>{dateDividerLabel(curTs)}</span>
                                    </div>
                                  ) : null}
                                  <article
                                    className="im-topic-row"
                                    data-testid="im-topic-row"
                                    data-thread-id={t.threadId}
                                    data-local-status={t.localStatus || undefined}
                                  >
                                    <div className="im-topic-av-col">
                                      <ImAvatar
                                        scope={im.cacheScope}
                                        avatarKey={root.sender.avatarKey}
                                        fallback={Array.from(root.sender.name || '?')[0] ?? '?'}
                                        tone={avatarToneIndex(root.sender.id || root.sender.name || t.threadId)}
                                        size="sm"
                                      />
                                    </div>
                                    <div className="im-topic-col">
                                      <div className="im-topic-who">
                                        <span className="im-msg-sender">{root.sender.name}</span>
                                        {root.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
                                        {when ? <span className="im-time-tag short">{when}</span> : null}
                                        {!t.localStatus && !root.deleted ? (
                                          <div className="im-topic-who-acts">
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                copyMessageText(root);
                                              }}
                                            >
                                              <Copy aria-hidden="true" />
                                              <span>复制</span>
                                            </button>
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                prefillToButler(root);
                                              }}
                                            >
                                              <Send aria-hidden="true" />
                                              <span>转给管家</span>
                                            </button>
                                            <button
                                              type="button"
                                              className="im-act-link"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                prefillToNewTopic(root);
                                              }}
                                            >
                                              <MessageSquarePlus aria-hidden="true" />
                                              <span>开新话题</span>
                                            </button>
                                          </div>
                                        ) : null}
                                      </div>

                                      <div
                                        className={`im-topic-card${isActive ? ' is-active' : ''}`}
                                        data-testid={`im-topic-card-${t.threadId}`}
                                      >
                                        {t.topicTitle ? <h3 className="im-topic-title">{t.topicTitle}</h3> : null}
                                        <div className="im-topic-body">
                                          {renderMessageRichBody(root, {
                                            clampLong: true,
                                            expanded: Boolean(expandedTopics[t.threadId]),
                                            onToggleExpand: () =>
                                              setExpandedTopics((prev) => ({
                                                ...prev,
                                                [t.threadId]: !prev[t.threadId],
                                              })),
                                            omitTitle: t.topicTitle,
                                          })}
                                        </div>

                                        {t.replyCount > 0 || previews.length > 0 ? (
                                          <div className="im-topic-replies">
                                            {hiddenReplies > 0 ? (
                                              <button
                                                type="button"
                                                className="im-older-link"
                                                data-testid={`im-topic-older-${t.threadId}`}
                                                onClick={() => openThisDrawer(false)}
                                              >
                                                查看更早 {hiddenReplies} 条话题回复
                                              </button>
                                            ) : null}
                                            {previews.length > 0 ? (
                                              <div className="im-prev-list">
                                                {previews.map((pr: ImThreadPreviewReply) => (
                                                  <button
                                                    key={pr.msgId}
                                                    type="button"
                                                    className="im-prev-row"
                                                    onClick={() => openThisDrawer(false)}
                                                  >
                                                    <ImAvatar
                                                      scope={im.cacheScope}
                                                      avatarKey={pr.sender.avatarKey}
                                                      fallback={Array.from(pr.sender.name || '?')[0] ?? '?'}
                                                      tone={avatarToneIndex(pr.sender.id || pr.sender.name)}
                                                      size="xs"
                                                    />
                                                    <span className="im-prev-txt">
                                                      <span className="im-prev-who">{pr.sender.name}</span>
                                                      <span>{pr.text || (pr.hasImage ? '[图片]' : '回复了话题')}</span>
                                                    </span>
                                                  </button>
                                                ))}
                                              </div>
                                            ) : null}
                                          </div>
                                        ) : null}

                                        <div className="im-topic-foot">
                                          <button
                                            type="button"
                                            className="im-topic-reply-btn"
                                            data-testid={`im-topic-reply-btn-${t.threadId}`}
                                            onClick={() => openThisDrawer(true)}
                                          >
                                            <MessageCircle aria-hidden="true" />
                                            <span>回复话题</span>
                                          </button>
                                          {t.replyCount > 0 ? (
                                            <span className="im-topic-num short">{t.replyCount} 条回复</span>
                                          ) : null}
                                        </div>
                                      </div>

                                      {t.localStatus ? (
                                        <div
                                          className={`im-send-state is-${t.localStatus}`}
                                          data-testid={`im-send-state-${t.localStatus}`}
                                          role={t.localStatus === 'uncertain' || t.localStatus === 'not_sent' ? 'alert' : 'status'}
                                        >
                                          {t.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
                                          {t.localStatus === 'uncertain' || t.localStatus === 'not_sent' ? (
                                            <AlertTriangle aria-hidden="true" />
                                          ) : null}
                                          <span>{t.statusNote}</span>
                                          {t.localStatus === 'not_sent' ? (
                                            <>
                                              <button
                                                type="button"
                                                className="im-send-act"
                                                onClick={() => void im.retryFailedTopic(t.threadId)}
                                              >
                                                <RotateCcw aria-hidden="true" />
                                                <span>重试</span>
                                              </button>
                                              <button
                                                type="button"
                                                className="im-send-act"
                                                onClick={() => im.dismissLocalTopic(t.threadId)}
                                              >
                                                <Trash2 aria-hidden="true" />
                                                <span>删除</span>
                                              </button>
                                            </>
                                          ) : null}
                                          {t.localStatus === 'uncertain' ? (
                                            <button
                                              type="button"
                                              className="im-send-act"
                                              onClick={() => void im.refreshActiveChat()}
                                            >
                                              <RefreshCw aria-hidden="true" />
                                              <span>刷新核对</span>
                                            </button>
                                          ) : null}
                                        </div>
                                      ) : null}
                                    </div>
                                  </article>
                                </React.Fragment>
                              );
                            })
                          )}
                        </>
                      )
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

                        {displayRows.length === 0 ? (
                          <div className="im-empty-box">
                            <p>这个会话里还没有消息</p>
                            <span>{canSend ? '在下面写一句就能发出去。' : '这里只能看消息。'}</span>
                          </div>
                        ) : (
                          displayRows.map((row: ImDisplayRow, rIdx: number) => {
                            const prevRow: ImDisplayRow | undefined = rIdx > 0 ? displayRows[rIdx - 1] : undefined;
                            const curCreatedAt = row.kind === 'system' ? row.createdAt : row.message.createdAt;
                            const prevCreatedAt = prevRow
                              ? prevRow.kind === 'system'
                                ? prevRow.createdAt
                                : prevRow.message.createdAt
                              : '';
                            const curDay: string = messageDayKey(curCreatedAt);
                            const prevDay: string = prevCreatedAt ? messageDayKey(prevCreatedAt) : '';
                            const showDateDiv: boolean = Boolean(curDay && curDay !== prevDay);

                            if (row.kind === 'system') {
                              return (
                                <React.Fragment key={`sys:${row.msgId}`}>
                                  {showDateDiv ? (
                                    <div className="im-date-div" data-testid="im-date-div">
                                      <span>{dateDividerLabel(row.createdAt)}</span>
                                    </div>
                                  ) : null}
                                  <div className="im-sys-row" data-testid="im-sys-row" role="note">
                                    <span className="im-sys-note">
                                      <span>{row.text}</span>
                                      {row.count > 1 ? <span className="im-sys-num short">· 折叠 {row.count} 条</span> : null}
                                    </span>
                                  </div>
                                </React.Fragment>
                              );
                            }

                            const m: ImMessage = row.message;
                            const prevMsg: ImMessage | undefined = prevRow?.kind === 'message' ? prevRow.message : undefined;
                            const merged: boolean = !showDateDiv && shouldMergeMessages(prevMsg, m);
                            const hasRichCard: boolean = Boolean(!m.deleted && m.card);
                            const hasSummaryCard: boolean = Boolean(!m.deleted && !m.card && m.summaryCard);
                            const segments = splitMessageSegments(m.text, m.mentions);
                            const when: string = formatImClock(m.createdAt);
                            const localImgFiles: SayFile[] = (m.localFiles ?? []).filter((f: SayFile) => f.mime.startsWith('image/'));
                            const showBubble: boolean = !hasRichCard && (
                              m.deleted
                              || Boolean(m.replyTo)
                              || (!hasSummaryCard && (!isAttachmentPlaceholder(m.text, m.attachments) && Boolean(m.text)))
                              || m.attachments.length > 0
                              || localImgFiles.length > 0
                            );
                            const threadKey: string = m.threadId || m.msgId;

                            return (
                              <React.Fragment key={m.msgId}>
                                {showDateDiv ? (
                                  <div className="im-date-div" data-testid="im-date-div">
                                    <span>{dateDividerLabel(m.createdAt)}</span>
                                  </div>
                                ) : null}
                                <article
                                  className={[
                                    'im-msg-item',
                                    m.sender.isSelf && !hasRichCard ? 'is-self' : '',
                                    hasRichCard ? 'has-card' : '',
                                    merged ? 'is-merged' : '',
                                    actsMsgId === m.msgId ? 'acts-on' : '',
                                    flashMsgId === m.msgId ? 'is-flash' : '',
                                  ].filter(Boolean).join(' ')}
                                  data-testid="im-msg-item"
                                  data-msg-id={m.msgId}
                                  data-local-status={m.localStatus || undefined}
                                  onClick={singlePane ? () => setActsMsgId((cur: string) => (cur === m.msgId ? '' : m.msgId)) : undefined}
                                >
                                  {merged ? (
                                    <span className="im-msg-av-slot" aria-hidden="true">
                                      {when ? <span className="im-msg-hover-time">{when}</span> : null}
                                    </span>
                                  ) : (
                                    <ImAvatar
                                      scope={im.cacheScope}
                                      avatarKey={m.sender.avatarKey}
                                      fallback={Array.from(m.sender.name)[0] ?? '?'}
                                      tone={avatarToneIndex(m.sender.id || m.sender.name)}
                                      size="sm"
                                    />
                                  )}

                                  <div className="im-msg-body-wrap">
                                    {!merged ? (
                                      <div className="im-msg-who">
                                        <span className="im-msg-sender">{m.sender.name}</span>
                                        {m.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
                                        {when ? <span className="im-time-tag short">{when}</span> : null}
                                      </div>
                                    ) : null}

                                    {hasRichCard && m.card ? (
                                      <ImCardView
                                        card={m.card}
                                        openUrl={m.openUrl || activeOpenUrl}
                                        openExternalLabel={app.openExternalLabel}
                                        renderImage={
                                          canSeeImages && im.selectedChatId
                                            ? (blk: Extract<ImCardBlock, { type: 'image' }>) =>
                                                blk.resourceKey ? (
                                                  <ChatImage
                                                    att={{
                                                      kind: 'image',
                                                      name: blk.alt || '图片',
                                                      summary: blk.alt || '[图片]',
                                                      resourceKey: blk.resourceKey,
                                                    }}
                                                    chatId={im.selectedChatId}
                                                    msgId={m.msgId}
                                                    aspectRatio={blk.aspectRatio}
                                                    fetchMedia={im.fetchMedia}
                                                  />
                                                ) : null
                                            : undefined
                                        }
                                        renderFile={(blk: Extract<ImCardBlock, { type: 'file' }>) => {
                                          const dlKey = `${m.msgId}:${blk.resourceKey ?? blk.name}`;
                                          return (
                                            <AttachmentCard
                                              att={{
                                                kind: 'file',
                                                name: blk.name,
                                                summary: blk.summary || blk.name,
                                                sizeBytes: blk.sizeBytes,
                                                resourceKey: blk.resourceKey,
                                              }}
                                              canDownload={Boolean(canDownloadFiles && blk.resourceKey && im.selectedChatId)}
                                              downloading={downloadingKey === dlKey}
                                              onDownload={() => {
                                                if (im.selectedChatId && blk.resourceKey) {
                                                  void triggerFileDownload(im.selectedChatId, m.msgId, blk);
                                                }
                                              }}
                                            />
                                          );
                                        }}
                                      />
                                    ) : null}

                                    {hasSummaryCard && m.summaryCard ? (
                                      <ImSummaryCardView card={m.summaryCard} />
                                    ) : null}

                                    {showBubble ? (
                                      <div className={`im-msg-bubble${m.deleted ? ' is-deleted' : ''}`}>
                                        {m.replyTo ? (
                                          <button
                                            type="button"
                                            className="im-msg-quote"
                                            data-testid="im-msg-quote"
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              if (m.replyTo?.msgId) jumpToMessage(m.replyTo.msgId);
                                            }}
                                          >
                                            {m.replyTo.senderName ? `${m.replyTo.senderName}：` : ''}
                                            {m.replyTo.snippet || '引用了一条消息'}
                                          </button>
                                        ) : null}

                                        {m.deleted ? (
                                          <p className="im-msg-text">（该消息已撤回或删除）</p>
                                        ) : isAttachmentPlaceholder(m.text, m.attachments) || !m.text ? null : (
                                          <p className="im-msg-text">
                                            {segments.map((seg, idx: number) =>
                                              seg.kind === 'mention' ? (
                                                <span key={idx} className="im-at-chip">
                                                  {seg.text}
                                                </span>
                                              ) : seg.kind === 'url' && seg.href ? (
                                                <a
                                                  key={idx}
                                                  href={seg.href}
                                                  target="_blank"
                                                  rel="noopener noreferrer"
                                                  className="im-msg-link"
                                                  onClick={(e) => e.stopPropagation()}
                                                >
                                                  {seg.text}
                                                </a>
                                              ) : (
                                                <React.Fragment key={idx}>{seg.text}</React.Fragment>
                                              ),
                                            )}
                                          </p>
                                        )}

                                        {m.localStatus && localImgFiles.length > 0 ? (
                                          <div className="im-att-list">
                                            <div className="im-local-imgs">
                                              {localImgFiles.map((f: SayFile) => {
                                                const loc = localImage(f.id);
                                                return loc ? (
                                                  <img key={f.id} src={loc.src} alt={f.name} className="im-local-img" />
                                                ) : (
                                                  <AttachmentCard
                                                    key={f.id}
                                                    att={{ kind: 'image', name: f.name, sizeBytes: f.size, summary: f.name }}
                                                  />
                                                );
                                              })}
                                            </div>
                                          </div>
                                        ) : null}

                                        {m.attachments.length > 0 && !(m.localStatus && localImgFiles.length === m.attachments.length) ? (
                                          <div className="im-att-list">
                                            {m.attachments.map((att: ImAttachment, aIdx: number) => {
                                              if (m.localStatus && att.kind === 'image' && localImgFiles.length > 0) return null;
                                              if (canSeeImages && att.resourceKey && isImageKind(att) && im.selectedChatId) {
                                                return (
                                                  <ChatImage
                                                    key={`${att.resourceKey}-${aIdx}`}
                                                    att={att}
                                                    chatId={im.selectedChatId}
                                                    msgId={m.msgId}
                                                    fetchMedia={im.fetchMedia}
                                                  />
                                                );
                                              }
                                              const dlKey = `${m.msgId}:${att.resourceKey ?? att.name}`;
                                              const downloadable: boolean = Boolean(
                                                canDownloadFiles && att.kind === 'file' && att.resourceKey && im.selectedChatId,
                                              );
                                              return (
                                                <AttachmentCard
                                                  key={aIdx}
                                                  att={att}
                                                  canDownload={downloadable}
                                                  downloading={downloadingKey === dlKey}
                                                  onDownload={
                                                    downloadable
                                                      ? () => void triggerFileDownload(im.selectedChatId, m.msgId, att)
                                                      : undefined
                                                  }
                                                />
                                              );
                                            })}
                                          </div>
                                        ) : null}
                                      </div>
                                    ) : null}

                                    {/* 普通群话题串入口：严格仅当 threadMsgType===1 或 replyCount>0 渲染 */}
                                    {!m.deleted && isTopicRootMessage(m) && im.selectedChatId ? (
                                      <button
                                        type="button"
                                        className={`im-thread-bar${im.drawerThread?.threadId === threadKey ? ' is-active' : ''}`}
                                        data-testid={`im-thread-pill-${m.msgId}`}
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          openDrawerFor(
                                            {
                                              chatId: im.selectedChatId,
                                              threadId: threadKey,
                                              rootMsgId: m.msgId,
                                              topicTitle: '',
                                              rootMessage: m,
                                              replyCount: m.replyCount ?? 0,
                                              isNormalGroupThread: true,
                                            },
                                            [],
                                            false,
                                          );
                                        }}
                                      >
                                        {m.threadPreviewAvatars && m.threadPreviewAvatars.length > 0 ? (
                                          <span className="im-thread-avs" aria-hidden="true">
                                            {m.threadPreviewAvatars.slice(0, 3).map((avKey, avIdx) => (
                                              <ImAvatar
                                                key={`${avKey}-${avIdx}`}
                                                scope={im.cacheScope}
                                                avatarKey={avKey}
                                                fallback="·"
                                                tone={avatarToneIndex(avKey || String(avIdx))}
                                                size="xs"
                                              />
                                            ))}
                                          </span>
                                        ) : (
                                          <MessageCircle className="im-thread-ic" aria-hidden="true" />
                                        )}
                                        <span className="im-thread-label">
                                          {m.replyCount && m.replyCount > 0 ? `${m.replyCount} 条话题回复` : '查看话题'}
                                        </span>
                                        {m.latestReplyTs ? (
                                          <span className="im-thread-ts short">{formatImClock(m.latestReplyTs)}</span>
                                        ) : null}
                                        <ChevronRight className="im-thread-chev" aria-hidden="true" />
                                      </button>
                                    ) : null}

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
                                        {m.localStatus === 'not_sent' ? (
                                          <>
                                            <button
                                              type="button"
                                              className="im-send-act"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                void im.retryFailedMessage(m.msgId);
                                              }}
                                            >
                                              <RotateCcw aria-hidden="true" />
                                              <span>重试</span>
                                            </button>
                                            <button
                                              type="button"
                                              className="im-send-act"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                im.dismissLocalMessage(m.msgId);
                                              }}
                                            >
                                              <Trash2 aria-hidden="true" />
                                              <span>删除</span>
                                            </button>
                                          </>
                                        ) : null}
                                        {m.localStatus === 'uncertain' ? (
                                          <button
                                            type="button"
                                            className="im-send-act"
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              void im.refreshActiveChat();
                                            }}
                                          >
                                            <RefreshCw aria-hidden="true" />
                                            <span>刷新核对</span>
                                          </button>
                                        ) : null}
                                      </div>
                                    ) : null}

                                    {!m.deleted && !m.localStatus ? (
                                      <div className="im-msg-acts">
                                        <button
                                          type="button"
                                          className="im-act-link"
                                          data-testid="im-act-copy"
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            copyMessageText(m);
                                          }}
                                        >
                                          <Copy aria-hidden="true" />
                                          <span>复制</span>
                                        </button>
                                        {canSend && canReply && im.selectedChatId ? (
                                          <button
                                            type="button"
                                            className="im-act-link"
                                            data-testid="im-act-reply"
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              im.setReplyTo({
                                                msgId: m.msgId,
                                                senderName: m.sender.name,
                                                snippet: (m.text || m.card?.header?.title || m.attachments[0]?.summary || '').slice(0, 60),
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
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            prefillToButler(m);
                                          }}
                                        >
                                          <Send aria-hidden="true" />
                                          <span>转给管家</span>
                                        </button>
                                        <button
                                          type="button"
                                          className="im-act-link"
                                          data-testid="im-act-to-new"
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            prefillToNewTopic(m);
                                          }}
                                        >
                                          <MessageSquarePlus aria-hidden="true" />
                                          <span>开新话题</span>
                                        </button>
                                      </div>
                                    ) : null}
                                  </div>
                                </article>
                              </React.Fragment>
                            );
                          })
                        )}
                      </>
                    )}
                  </div>

                  {/* 底部操作区：话题群默认左对齐 + 新建话题并可就地展开；普通会话常规输入框 */}
                  <div
                    className={im.isTopicMode ? 'im-topic-dock' : 'im-composer-dock'}
                    data-testid={im.isTopicMode ? 'im-topic-dock' : 'im-composer-dock'}
                  >
                    {!im.isTopicMode && im.replyTo ? (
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
                          <span>选择要 @ 的人</span>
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
                        <span>{im.isTopicMode ? '这里只能看话题' : '这里只能看消息'}</span>
                        {activeOpenUrl ? (
                          <a href={activeOpenUrl} target="_blank" rel="noopener noreferrer" className="im-perm-btn">
                            {app.openExternalLabel}
                          </a>
                        ) : null}
                      </div>
                    ) : im.isTopicMode && !topicComposerOpen ? (
                      <button
                        type="button"
                        className="im-new-topic-btn"
                        data-testid="im-new-topic-btn"
                        onClick={() => {
                          setTopicComposerOpen(true);
                          window.requestAnimationFrame(() => composerRef.current?.focus());
                        }}
                      >
                        <Plus aria-hidden="true" />
                        <span>新建话题</span>
                      </button>
                    ) : (
                      <div
                        className={`im-composer-card${im.isTopicMode ? ' im-topic-composer' : ''}`}
                        data-testid={im.isTopicMode ? 'im-topic-composer' : undefined}
                      >
                        {im.isTopicMode ? (
                          <input
                            ref={topicTitleRef}
                            type="text"
                            className="im-topic-title-input"
                            value={topicTitle}
                            maxLength={200}
                            disabled={!canSendText}
                            placeholder="话题标题（选填）"
                            aria-label="话题标题（选填）"
                            data-testid="im-topic-title-input"
                            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTopicTitle(e.target.value)}
                            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                              if (e.key === 'Escape' && !topicTitle.trim() && !composerText.trim() && atts.items.length === 0) {
                                e.preventDefault();
                                setTopicComposerOpen(false);
                              } else if (e.key === 'Enter') {
                                e.preventDefault();
                                composerRef.current?.focus();
                              }
                            }}
                          />
                        ) : null}

                        {atts.items.length > 0 ? (
                          <div className="im-draft-atts" data-testid="im-draft-atts">
                            {atts.items.map((a: Attachment) => (
                              <div key={a.key} className={`im-draft-att is-${a.phase}`}>
                                {a.image && a.thumb ? (
                                  <img src={a.thumb} alt={a.name} className="im-draft-thumb" />
                                ) : (
                                  <span className="im-draft-ico" aria-hidden="true">
                                    {a.image ? <ImageIcon /> : <FileText />}
                                  </span>
                                )}
                                <div className="im-draft-info">
                                  <span className="im-draft-name">{a.name}</span>
                                  <span className="im-draft-meta">
                                    {a.phase === 'uploading'
                                      ? `上传中 ${Math.round(a.progress * 100)}%`
                                      : a.phase === 'failed'
                                        ? a.error || '上传失败'
                                        : formatAttachmentSize(a.size)}
                                  </span>
                                </div>
                                {a.phase === 'failed' ? (
                                  <button
                                    type="button"
                                    className="im-draft-act"
                                    aria-label={`重试上传 ${a.name}`}
                                    onClick={() => atts.retry(a.key)}
                                  >
                                    <RotateCcw aria-hidden="true" />
                                  </button>
                                ) : null}
                                <button
                                  type="button"
                                  className="im-draft-act"
                                  aria-label={`移除附件 ${a.name}`}
                                  onClick={() => atts.remove(a.key)}
                                >
                                  <X aria-hidden="true" />
                                </button>
                              </div>
                            ))}
                          </div>
                        ) : null}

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
                          disabled={!canSendText}
                          placeholder={
                            !canSendText
                              ? '可添加图片或文件发送…'
                              : im.isTopicMode
                                ? `在 ${activeChatTitle} 发布新话题… 输入 @ 选择群成员`
                                : im.draftDm
                                  ? `给 ${im.draftDm.title} 发第一条私聊消息…`
                                  : isGroupChat
                                    ? `发消息到 ${activeChatTitle}… 输入 @ 选择群成员`
                                    : `发私聊给 ${activeChatTitle}…`
                          }
                          aria-label={im.isTopicMode ? '输入新话题内容' : '输入消息内容'}
                          data-testid="im-composer-input"
                          onCompositionStart={() => { composingRef.current = true; }}
                          onCompositionEnd={() => { composingRef.current = false; }}
                          onChange={onComposerChange}
                          onKeyDown={onComposerKeyDown}
                          onPaste={onComposerPaste}
                        />

                        {canSendImage ? (
                          <input
                            ref={imgInputRef}
                            type="file"
                            accept="image/*"
                            multiple
                            className="im-hidden-input"
                            onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                              if (e.target.files?.length) void enqueueOutboundFiles(e.target.files);
                              e.target.value = '';
                            }}
                          />
                        ) : null}
                        {canSendFile ? (
                          <input
                            ref={fileInputRef}
                            type="file"
                            multiple
                            className="im-hidden-input"
                            onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                              if (e.target.files?.length) void enqueueOutboundFiles(e.target.files);
                              e.target.value = '';
                            }}
                          />
                        ) : null}

                        <div className="im-composer-bar">
                          <div className="im-composer-tools">
                            {canSendImage ? (
                              <button
                                type="button"
                                className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                                aria-label="发送图片"
                                title="发送图片（支持粘贴截图）"
                                data-testid="im-tool-image"
                                onClick={() => imgInputRef.current?.click()}
                              >
                                <ImageIcon aria-hidden="true" />
                                {desktop ? <span>图片</span> : null}
                              </button>
                            ) : null}
                            {canSendFile ? (
                              <button
                                type="button"
                                className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                                aria-label="发送文件"
                                title="发送文件（单个 ≤ 20 MB）"
                                data-testid="im-tool-file"
                                onClick={() => fileInputRef.current?.click()}
                              >
                                <Paperclip aria-hidden="true" />
                                {desktop ? <span>文件</span> : null}
                              </button>
                            ) : null}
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
                          </div>
                          <div className="im-composer-acts">
                            {im.isTopicMode ? (
                              <button
                                type="button"
                                className="im-cancel-btn"
                                onClick={() => {
                                  setTopicComposerOpen(false);
                                  setTopicTitle('');
                                  setComposerText('');
                                  setSelectedMentions([]);
                                  atts.clear();
                                }}
                              >
                                取消
                              </button>
                            ) : null}
                            <button
                              type="button"
                              className="im-send-btn"
                              disabled={!canSubmitNow}
                              aria-label={im.isTopicMode ? '发布话题' : '发送消息'}
                              data-testid="im-send-btn"
                              data-send-mode={im.isTopicMode ? 'topic' : 'message'}
                              onClick={() => handleSend()}
                            >
                              <Send aria-hidden="true" />
                              <span>{!atts.ready ? '上传中…' : im.isTopicMode ? '发布话题' : '发送'}</span>
                            </button>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                </>
              )}
            </section>
          ) : null}

          {/* 中屏覆盖遮罩 */}
          {showDrawer && drawerOverlay ? (
            <div className="im-drawer-scrim" onClick={im.closeTopicDrawer} aria-hidden="true" />
          ) : null}

          {/* 统一话题详情抽屉：话题群与普通群话题串共用 */}
          {showDrawer && im.drawerThread ? (
            <aside
              className={`im-topic-drawer${singlePane ? ' is-full' : drawerOverlay ? ' is-overlay' : ''}`}
              aria-label="话题详情"
              data-testid="im-topic-drawer"
            >
              <header className="im-drawer-hdr">
                <div className="im-drawer-hdr-l">
                  {singlePane ? (
                    <button
                      type="button"
                      className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                      aria-label="返回话题列表"
                      data-testid="im-drawer-back"
                      onClick={im.closeTopicDrawer}
                    >
                      <ArrowLeft aria-hidden="true" />
                    </button>
                  ) : null}
                  <h3 className="im-drawer-title">话题</h3>
                  {im.drawerThread.isNormalGroupThread ? <span className="im-drawer-sub">普通群话题串</span> : null}
                </div>
                <div className="im-drawer-hdr-r">
                  <button
                    type="button"
                    className={desktop ? 'im-ico-btn' : 'im-m-ico'}
                    aria-label="刷新话题回复"
                    title="刷新话题回复"
                    disabled={im.drawerLoading}
                    onClick={() => void im.refreshDrawer()}
                  >
                    <RefreshCw className={im.drawerLoading ? 'im-spin' : undefined} aria-hidden="true" />
                  </button>
                  {!singlePane ? (
                    <button
                      type="button"
                      className="im-ico-btn"
                      aria-label="关闭话题详情"
                      data-testid="im-drawer-close"
                      onClick={im.closeTopicDrawer}
                    >
                      <X aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              </header>

              <div
                ref={drawerFeedRef}
                className="im-drawer-feed"
                data-testid="im-drawer-feed"
                onScroll={onDrawerScroll}
              >
                <div className="im-drawer-root">
                  <div className="im-drawer-root-hd">
                    <ImAvatar
                      scope={im.cacheScope}
                      avatarKey={im.drawerThread.rootMessage.sender.avatarKey}
                      fallback={Array.from(im.drawerThread.rootMessage.sender.name || '?')[0] ?? '?'}
                      tone={avatarToneIndex(im.drawerThread.rootMessage.sender.id || im.drawerThread.rootMessage.sender.name)}
                      size="sm"
                    />
                    <div className="im-drawer-root-meta">
                      <span className="im-msg-sender">{im.drawerThread.rootMessage.sender.name}</span>
                      {formatImClock(im.drawerThread.rootMessage.createdAt) ? (
                        <span className="im-time-tag short">
                          {formatImClock(im.drawerThread.rootMessage.createdAt)}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  {im.drawerThread.topicTitle ? (
                    <h4 className="im-topic-title">{im.drawerThread.topicTitle}</h4>
                  ) : null}
                  <div className="im-topic-body">
                    {renderMessageRichBody(im.drawerThread.rootMessage, {
                      omitTitle: im.drawerThread.topicTitle,
                    })}
                  </div>
                </div>

                <div className="im-drawer-div">
                  <span>{im.drawerReplyCount > 0 ? `${im.drawerReplyCount} 条话题回复` : '还没有回复'}</span>
                </div>

                {im.drawerLoading && im.drawerReplyCount > im.drawerMessages.length ? (
                  <div className="im-drawer-sync" role="status">
                    <Loader2 className="im-spin" aria-hidden="true" />
                    <span>正在补齐更早 {im.drawerReplyCount - im.drawerMessages.length} 条回复…</span>
                  </div>
                ) : im.drawerLoading && im.drawerMessages.length === 0 ? (
                  <div className="im-drawer-sync" role="status">
                    <Loader2 className="im-spin" aria-hidden="true" />
                    <span>正在加载回复…</span>
                  </div>
                ) : null}

                {im.drawerError ? (
                  <div className="im-inline-err" role="alert">
                    <span>{im.drawerError}</span>
                    <button type="button" className="im-send-act" onClick={() => void im.refreshDrawer()}>
                      <RefreshCw aria-hidden="true" />
                      <span>重试</span>
                    </button>
                  </div>
                ) : null}

                {im.drawerHasMore ? (
                  <div className="im-older-wrap">
                    <button
                      type="button"
                      className="im-older-btn"
                      disabled={im.drawerLoadingOlder}
                      data-testid="im-drawer-load-older"
                      onClick={() => {
                        const el: HTMLDivElement | null = drawerFeedRef.current;
                        if (el) drawerScrollAnchorRef.current = { height: el.scrollHeight, top: el.scrollTop };
                        void im.loadOlderDrawerMessages();
                      }}
                    >
                      {im.drawerLoadingOlder ? '正在加载更早回复…' : '加载更早回复'}
                    </button>
                  </div>
                ) : null}

                {im.drawerMessages.map((rm: ImMessage) => {
                  const rWhen: string = formatImClock(rm.createdAt);
                  return (
                    <article
                      key={rm.msgId}
                      className="im-drawer-reply"
                      data-testid="im-drawer-reply"
                      data-msg-id={rm.msgId}
                      data-local-status={rm.localStatus || undefined}
                    >
                      <ImAvatar
                        scope={im.cacheScope}
                        avatarKey={rm.sender.avatarKey}
                        fallback={Array.from(rm.sender.name || '?')[0] ?? '?'}
                        tone={avatarToneIndex(rm.sender.id || rm.sender.name)}
                        size="sm"
                      />
                      <div className="im-drawer-reply-body">
                        <div className="im-msg-who">
                          <span className="im-msg-sender">{rm.sender.name}</span>
                          {rm.sender.kind === 'bot' ? <span className="im-mini-tag short">机器人</span> : null}
                          {rWhen ? <span className="im-time-tag short">{rWhen}</span> : null}
                        </div>
                        {renderMessageRichBody(rm)}
                        {rm.localStatus ? (
                          <div
                            className={`im-send-state is-${rm.localStatus}`}
                            data-testid={`im-drawer-send-state-${rm.localStatus}`}
                            role={rm.localStatus === 'uncertain' || rm.localStatus === 'not_sent' ? 'alert' : 'status'}
                          >
                            {rm.localStatus === 'sent' ? <Check aria-hidden="true" /> : null}
                            {rm.localStatus === 'uncertain' || rm.localStatus === 'not_sent' ? (
                              <AlertTriangle aria-hidden="true" />
                            ) : null}
                            <span>{rm.statusNote}</span>
                            {rm.localStatus === 'not_sent' ? (
                              <>
                                <button
                                  type="button"
                                  className="im-send-act"
                                  onClick={() => void im.retryFailedDrawerMessage(rm.msgId)}
                                >
                                  <RotateCcw aria-hidden="true" />
                                  <span>重试</span>
                                </button>
                                <button
                                  type="button"
                                  className="im-send-act"
                                  onClick={() => im.dismissLocalDrawerMessage(rm.msgId)}
                                >
                                  <Trash2 aria-hidden="true" />
                                  <span>删除</span>
                                </button>
                              </>
                            ) : null}
                            {rm.localStatus === 'uncertain' ? (
                              <button
                                type="button"
                                className="im-send-act"
                                onClick={() => void im.refreshDrawer()}
                              >
                                <RefreshCw aria-hidden="true" />
                                <span>刷新核对</span>
                              </button>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    </article>
                  );
                })}
              </div>

              <div className="im-drawer-foot">
                {!canSend || !canReply ? (
                  <div className="im-readonly-dock">
                    <span>这里只能看回复</span>
                  </div>
                ) : (
                  <div className="im-composer-card im-drawer-composer">
                    {drawerAtts.items.length > 0 ? (
                      <div className="im-draft-atts">
                        {drawerAtts.items.map((a: Attachment) => (
                          <div key={a.key} className={`im-draft-att is-${a.phase}`}>
                            {a.image && a.thumb ? (
                              <img src={a.thumb} alt={a.name} className="im-draft-thumb" />
                            ) : (
                              <span className="im-draft-ico" aria-hidden="true">
                                {a.image ? <ImageIcon /> : <FileText />}
                              </span>
                            )}
                            <div className="im-draft-info">
                              <span className="im-draft-name">{a.name}</span>
                              <span className="im-draft-meta">
                                {a.phase === 'uploading'
                                  ? `上传中 ${Math.round(a.progress * 100)}%`
                                  : a.phase === 'failed'
                                    ? a.error || '上传失败'
                                    : formatAttachmentSize(a.size)}
                              </span>
                            </div>
                            <button
                              type="button"
                              className="im-draft-act"
                              aria-label={`移除附件 ${a.name}`}
                              onClick={() => drawerAtts.remove(a.key)}
                            >
                              <X aria-hidden="true" />
                            </button>
                          </div>
                        ))}
                      </div>
                    ) : null}

                    <textarea
                      ref={drawerTaRef}
                      className="im-composer-ta"
                      rows={1}
                      value={drawerText}
                      disabled={!canSendText}
                      placeholder={canSendText ? '回复话题…' : '可添加图片或文件回复…'}
                      aria-label="回复话题内容"
                      data-testid="im-drawer-input"
                      onCompositionStart={() => { drawerComposingRef.current = true; }}
                      onCompositionEnd={() => { drawerComposingRef.current = false; }}
                      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setDrawerText(e.target.value)}
                      onKeyDown={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
                        if (e.nativeEvent.isComposing || drawerComposingRef.current || e.keyCode === 229) return;
                        if (desktop && e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          handleDrawerSend();
                        }
                      }}
                      onPaste={(e: React.ClipboardEvent<HTMLTextAreaElement>) => {
                        if (!canSendImage && !canSendFile) return;
                        const files: File[] = [];
                        for (const item of Array.from(e.clipboardData?.items ?? [])) {
                          if (item.kind === 'file') {
                            const f = item.getAsFile();
                            if (f) files.push(f);
                          }
                        }
                        if (!files.length) return;
                        e.preventDefault();
                        void enqueueDrawerFiles(files);
                      }}
                    />

                    {canSendImage ? (
                      <input
                        ref={drawerImgInputRef}
                        type="file"
                        accept="image/*"
                        multiple
                        className="im-hidden-input"
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          if (e.target.files?.length) void enqueueDrawerFiles(e.target.files);
                          e.target.value = '';
                        }}
                      />
                    ) : null}
                    {canSendFile ? (
                      <input
                        ref={drawerFileInputRef}
                        type="file"
                        multiple
                        className="im-hidden-input"
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          if (e.target.files?.length) void enqueueDrawerFiles(e.target.files);
                          e.target.value = '';
                        }}
                      />
                    ) : null}

                    <div className="im-composer-bar">
                      <div className="im-composer-tools">
                        {canSendImage ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="添加图片"
                            onClick={() => drawerImgInputRef.current?.click()}
                          >
                            <ImageIcon aria-hidden="true" />
                          </button>
                        ) : null}
                        {canSendFile ? (
                          <button
                            type="button"
                            className={desktop ? 'im-tool-btn' : 'im-m-ico'}
                            aria-label="添加文件"
                            onClick={() => drawerFileInputRef.current?.click()}
                          >
                            <Paperclip aria-hidden="true" />
                          </button>
                        ) : null}
                        {im.drawerThread.isNormalGroupThread ? (
                          <label className="im-sync-chat-chk">
                            <input
                              type="checkbox"
                              checked={drawerSyncToChat}
                              data-testid="im-drawer-sync-chat"
                              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setDrawerSyncToChat(e.target.checked)}
                            />
                            <span>同时发送到群</span>
                          </label>
                        ) : (
                          <span className="im-drawer-hint">仅回复当前话题</span>
                        )}
                      </div>
                      <button
                        type="button"
                        className="im-send-btn"
                        disabled={!canDrawerSubmitNow}
                        aria-label="发送话题回复"
                        data-testid="im-drawer-send-btn"
                        onClick={handleDrawerSend}
                      >
                        <Send aria-hidden="true" />
                        <span>{!drawerAtts.ready ? '上传中…' : '回复'}</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </aside>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};
