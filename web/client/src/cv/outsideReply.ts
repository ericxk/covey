/**
 * 外部直答话题（数据约定 v106）「同时发回原会话」外发开关的纯逻辑与文案构造。
 * 零 DOM / React 依赖，供 Composer / Conversation / OutsideReplyBar / ConvBits / sendOp 与单测共用。
 */
import type { SnapshotTopic } from '@shared/api.interface';
import { outsideTopicTitle, topicAllows } from './groups';

export type OutsideChatType = 'group' | 'p2p' | 'unknown';

export interface OutsideTargetMeta {
  /** 外部会话原始名称（去首尾空白，未知时为空串） */
  title: string;
  /** 外部会话类型：群聊、私聊或旧版未知 */
  chatType: OutsideChatType;
  /** 会话类型短名：群聊 / 私聊 / 外部会话 */
  chatKindLabel: string;
  /** 面向用户的完整去向称呼（如 外部群「项目讨论群」 / 原外部群聊） */
  displayTarget: string;
  /** 简短去向称呼（如 「项目讨论群」 / 原外部群聊，用于关闭态旁注与气泡/重试按钮） */
  shortTarget: string;
  /** 对应聊天插件此刻是否明确离线（仅 can_reply_external === false 为 true） */
  pluginOffline: boolean;
}

export interface OutsideReplyCopy {
  switchLabel: string;
  offSummary: string;
  onSummary: string;
  onLead: string;
  onLeadMobile: string;
  onSub: string;
  sendTitle: string;
  sendAriaLabel: string;
}

export const OUTSIDE_ANSWER_LOCK_TEXT = '这句会作为问题的回答，回复去向跟提问那一轮';

function clipText(text: string, maxChars: number): string {
  const chars: string[] = Array.from(text);
  if (chars.length <= maxChars) return text;
  return maxChars > 1 ? `${chars.slice(0, maxChars - 1).join('')}…` : '…';
}

/** 该话题是否应展示「同时发回原会话」开关：仅带 outside 且允许 say 的 v106+ 外部直答话题显示；普通私聊、普通群和旧版只读外部话题不显示 */
export function canUseOutsideReply(
  t: Pick<SnapshotTopic, 'outside' | 'ops'> | undefined | null,
): boolean {
  return Boolean(t?.outside && topicAllows(t, 'say'));
}

/** 解析外部直答话题的原会话元信息 */
export function outsideTargetMeta(
  t: Pick<SnapshotTopic, 'outside'> | undefined | null,
): OutsideTargetMeta | null {
  if (!t?.outside) return null;
  const title: string = outsideTopicTitle(t);
  const rawType: string | undefined = t.outside.chat_type;
  const chatType: OutsideChatType = rawType === 'group' ? 'group' : rawType === 'p2p' ? 'p2p' : 'unknown';
  const chatKindLabel: string = chatType === 'group' ? '群聊' : chatType === 'p2p' ? '私聊' : '外部会话';
  const displayTarget: string = title
    ? chatType === 'group'
      ? `外部群「${title}」`
      : chatType === 'p2p'
        ? `外部私聊「${title}」`
        : `外部会话「${title}」`
    : chatType === 'group'
      ? '原外部群聊'
      : chatType === 'p2p'
        ? '原外部私聊'
        : '原外部会话';
  const shortTarget: string = title ? `「${clipText(title, 18)}」` : displayTarget;
  const pluginOffline: boolean = t.outside.can_reply_external === false;
  return { title, chatType, chatKindLabel, displayTarget, shortTarget, pluginOffline };
}

/** 生成外发开关与去向提示文案（未知 chat_type 按保守群聊口径提示，离线引用真实按钮名「重新投递结果」） */
export function outsideReplyCopy(meta: OutsideTargetMeta): OutsideReplyCopy {
  const onSummary: string = meta.pluginOffline ? '待补发' : '已开启';
  const onLead: string = meta.pluginOffline
    ? `原会话插件离线，本轮先留在网页，待插件上线自动补发到${meta.displayTarget}`
    : meta.chatType === 'group'
      ? `本轮完成后将发回${meta.displayTarget}，群内成员可见`
      : meta.chatType === 'p2p'
        ? `本轮完成后将发回${meta.displayTarget}`
        : `本轮完成后将发回${meta.displayTarget}，对方或群内成员可见`;
  const onLeadMobile: string = meta.pluginOffline
    ? `插件离线，完成后先留网页，上线自动补发到${meta.displayTarget}（可点「重新投递结果」），发后自动关闭`
    : meta.chatType === 'group'
      ? `完成后将发回${meta.displayTarget}，群内成员可见；发后自动关闭`
      : meta.chatType === 'p2p'
        ? `完成后将发回${meta.displayTarget}；发后自动关闭`
        : `完成后将发回${meta.displayTarget}，对方或群内成员可见；发后自动关闭`;
  const onSub: string = meta.pluginOffline
    ? '也可在完成后点「重新投递结果」补发；发后自动关闭'
    : '失败、停止与待答问题仍仅自己可见；发后自动关闭';
  return {
    switchLabel: '同时发回原会话',
    offSummary: '仅留网页',
    onSummary,
    onLead,
    onLeadMobile,
    onSub,
    sendTitle: `发送并发回${meta.displayTarget}`,
    sendAriaLabel: `发送并发回${meta.displayTarget}`,
  };
}

/** 开启外发时的输入框占位提示；关闭或答题锁定时原样保留默认占位；排队/先聊别的等语境保留前置说明不整句覆盖 */
export function outsideReplyPlaceholder(
  meta: OutsideTargetMeta | null,
  enabled: boolean,
  opts: {
    running: boolean;
    desktop: boolean;
    fallback: string;
    lockedForAnswer?: boolean;
    contextPrefix?: string;
  },
): string {
  if (!enabled || !meta || opts.lockedForAnswer) return opts.fallback;
  const shortTarget: string = meta.title
    ? `「${clipText(meta.title, opts.desktop ? 16 : 10)}」`
    : meta.displayTarget;
  const prefix: string = (opts.contextPrefix || '').trim();
  if (prefix) {
    return opts.desktop
      ? `${prefix} · 完成后发回${shortTarget}`
      : `${prefix}（发回${shortTarget}）`;
  }
  if (!opts.desktop) {
    return `发消息，完成后发回${shortTarget}…`;
  }
  return opts.running
    ? `写后续内容，完成后发回${shortTarget}（去向不同将排在后面单独跑）`
    : `发消息，完成后发回${shortTarget}`;
}

/** 待发 / 失败气泡上的外发去向标记文案 */
export function outsidePendingLabel(meta: OutsideTargetMeta | null): string {
  return meta ? `将发回${meta.shortTarget}` : '将发回原会话';
}

/** 失败气泡重试按钮文案（明确标出重发会送往原会话，防隔日误发外部群） */
export function outsideResendLabel(meta: OutsideTargetMeta | null): string {
  return meta ? `重试并发回${meta.shortTarget}` : '重试并发回原会话';
}

/** 失败气泡 / 历史残留行重试按钮悬停提示（统一两处口径；外部话题等回答时明确标明排在问题后面） */
export function outsideResendTitle(
  base: string,
  meta: OutsideTargetMeta | null,
  opts: { replyExternal?: boolean; waitingQueue?: boolean } = {},
): string {
  const lead: string = opts.waitingQueue ? '排在问题后面发送' : base;
  if (opts.replyExternal) {
    return `${lead}（回复完成后将发回${meta?.displayTarget ?? '原会话'}）`;
  }
  return lead;
}

/** 外发失败气泡放回输入框时的轻提示：按当前开关态与等回答锁态准确措辞 */
export function outsideRestoreNotice(
  meta: OutsideTargetMeta | null,
  opts: { switchEnabled: boolean; lockedForAnswer: boolean },
): string {
  const target: string = meta?.displayTarget ?? '原会话';
  if (opts.lockedForAnswer) {
    return `原消息原本发回${target}；当前正在等待回答，发出后将作为问题的回答（回复去向跟提问那一轮）`;
  }
  if (opts.switchEnabled) {
    return `原消息原本发回${target}，当前「同时发回原会话」仍为开启状态，发送前请确认去向`;
  }
  return `原消息开启了「同时发回原会话」（${target}），开关已保持关闭，如需外发请重新打开`;
}

/** 识别后端 v106 补充去向不同转排队的回执（包含“没有并进去”），供前端轻提示展示给用户 */
export function apartReceiptNotice(kind: string, message: string): string {
  if (kind !== 'say') return '';
  const clean: string = message.trim();
  return clean.includes('没有并进去') ? clean : '';
}

/** 构造 say 载荷的外发字段：关闭时不携带 reply_external，开启时显式带 reply_external: true */
export function buildSayReplyExternal(enabled: boolean): { reply_external: true } | Record<string, never> {
  return enabled ? { reply_external: true } : {};
}

/** 切换话题或进入等回答锁态时强制复位为关闭，避免跨话题或问答结束后遗留开启态 */
export function nextReplyExternalState(opts: {
  prevTopicKey: string;
  nextTopicKey: string;
  current: boolean;
  lockedForAnswer?: boolean;
}): boolean {
  if (opts.lockedForAnswer || opts.prevTopicKey !== opts.nextTopicKey) return false;
  return opts.current;
}

/** 切换话题时强制复位为关闭，绝不跨话题串状态 */
export function nextReplyExternalOnTopicChange(
  prevTopicKey: string,
  nextTopicKey: string,
  current: boolean,
): boolean {
  return nextReplyExternalState({ prevTopicKey, nextTopicKey, current });
}
