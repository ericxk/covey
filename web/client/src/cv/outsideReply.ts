/**
 * 外部直答话题（数据约定 v106）「同时发回原会话」外发开关的纯逻辑与文案构造。
 * 零 DOM / React 依赖，供 Composer / Conversation / OutsideReplyBar 与单测共用。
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
  /** 对应聊天插件此刻是否明确离线（仅 can_reply_external === false 为 true） */
  pluginOffline: boolean;
}

export interface OutsideReplyCopy {
  switchLabel: string;
  offSummary: string;
  offTooltip: string;
  onBadge: string;
  onLead: string;
  onSub: string;
  sendTitle: string;
  sendAriaLabel: string;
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
  const pluginOffline: boolean = t.outside.can_reply_external === false;
  return { title, chatType, chatKindLabel, displayTarget, pluginOffline };
}

function clipForPlaceholder(text: string, maxChars: number): string {
  const chars: string[] = Array.from(text);
  if (chars.length <= maxChars) return text;
  return maxChars > 1 ? `${chars.slice(0, maxChars - 1).join('')}…` : '…';
}

/** 生成外发开关与醒目去向提示的全部面向用户文案 */
export function outsideReplyCopy(meta: OutsideTargetMeta): OutsideReplyCopy {
  const offTooltip: string = meta.title
    ? `来自${meta.chatKindLabel}「${meta.title}」，关闭时新回复只留在网页工作台`
    : '关闭时新回复只留在网页工作台，不发回原会话';
  const onBadge: string = meta.pluginOffline
    ? '插件离线 · 待补发'
    : meta.chatType === 'group'
      ? '将发回群聊'
      : '将发回原会话';
  const onLead: string = meta.pluginOffline
    ? `原会话插件当前离线，本轮完成后先留在网页，待插件上线自动补发到${meta.displayTarget}`
    : meta.chatType === 'group'
      ? `本轮回复完成后将发回${meta.displayTarget}，群内成员可见`
      : `本轮回复完成后将发回${meta.displayTarget}`;
  const onSub: string = meta.pluginOffline
    ? '也可在完成后点「重新投递」补发；本次发送后自动关闭开关'
    : '失败、停止与待答问题仍仅自己可见；本次发送后自动关闭开关';
  return {
    switchLabel: '同时发回原会话',
    offSummary: '仅留网页',
    offTooltip,
    onBadge,
    onLead,
    onSub,
    sendTitle: `发送并同时发回${meta.displayTarget}`,
    sendAriaLabel: `发送并同时发回${meta.displayTarget}`,
  };
}

/** 开启外发时的输入框占位提示；关闭时原样返回默认占位文案 */
export function outsideReplyPlaceholder(
  meta: OutsideTargetMeta | null,
  enabled: boolean,
  opts: { running: boolean; desktop: boolean; fallback: string },
): string {
  if (!enabled || !meta) return opts.fallback;
  const shortTarget: string = meta.title
    ? `「${clipForPlaceholder(meta.title, opts.desktop ? 18 : 10)}」`
    : meta.displayTarget;
  if (!opts.desktop) {
    return `回复将发回${shortTarget}…`;
  }
  return opts.running
    ? `写补充说明，本轮完成后将发回${shortTarget}`
    : `发消息，本轮回复完成后将发回${shortTarget}`;
}

/** 构造 say 载荷的外发字段：关闭时不携带 reply_external，开启时显式带 reply_external: true */
export function buildSayReplyExternal(enabled: boolean): { reply_external: true } | Record<string, never> {
  return enabled ? { reply_external: true } : {};
}

/** 发送完成后自动复位为关闭；发送被拦截（未真正发出）时保留当前开关态 */
export function nextReplyExternalAfterSend(sent: boolean, current: boolean): boolean {
  return sent ? false : current;
}

/** 切换话题时强制复位为关闭，绝不跨话题串状态 */
export function nextReplyExternalOnTopicChange(
  prevTopicKey: string,
  nextTopicKey: string,
  current: boolean,
): boolean {
  return prevTopicKey === nextTopicKey ? current : false;
}
