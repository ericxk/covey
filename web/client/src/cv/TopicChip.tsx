import React, { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { fetchTopicByNumber } from '@client/src/api/workbench';
import { mergeCatalogTopicIndex, useTopicIndexStore, type TopicIndex } from '@client/src/lib/topicIndex';
import { rememberTopicHint } from './archiveFetchState';
import { topicColor, topicIndex } from './look.gen';
import { usePaneContext, usePaneNavigate } from './PaneContext';
import { HAS_TOPIC_NUM_RE, resolvedTopicPath, splitTopicText, topicChipHref } from './topicRef';
import './topic-chip.css';

export interface TopicChipProps {
  /** 正整数话题编号 */
  number: number;
  /** 已知真实 topic_key 时直接传入；缺省时订阅本地编号索引并在未命中时按需查后端 */
  topicKey?: string | null;
  /** 可选附带标题（用于多来源芯片、简报分支等展示） */
  title?: string | null;
  /** 来自 Markdown 纯 T 号行内代码（保留轻量等宽代码底色） */
  codeLike?: boolean;
  /** 由正文推断的关联来源（轻虚线提示） */
  inferred?: boolean;
  /** 附带轻量标签（如托管态或推断标记） */
  badge?: string | null;
  /** 额外悬停说明 */
  tip?: string;
  className?: string;
  testId?: string;
  onAfterClick?: () => void;
}

/**
 * 全站统一可点击 T 号轻量芯片：
 * - 带 12 色话题圆点（number * 5 mod 12）与真实站内 href（支持右键复制链接、中键/⌘+点击新签打开）；
 * - 命中近期快照或已预热索引时直指 /topics/:key（桌面 Alt+点击由外壳捕获直接分屏）；
 * - 未命中近 30 天快照的更早话题渲染为轻虚线芯片（href="/topics/num/:number"），点击时按需调 /api/topics/by-number/:number
 *   实时解析真实 key 并回填索引后跳转（Alt+点击同样支持解析后直接分屏）。
 */
export const TopicChip: React.FC<TopicChipProps> = ({
  number,
  topicKey,
  title,
  codeLike = false,
  inferred = false,
  badge,
  tip,
  className,
  testId,
  onAfterClick,
}) => {
  const paneNav = usePaneNavigate();
  const { openInSplit } = usePaneContext();
  const indexedKey: string = useTopicIndexStore((s: TopicIndex) => (topicKey ? '' : (s.byNumber.get(number) ?? '')));
  const resolvedKey: string = (topicKey || '').trim() || indexedKey;
  const legacy: boolean = !resolvedKey;
  const [busy, setBusy] = useState<boolean>(false);
  const busyTimerRef = useRef<number>(0);
  const inFlightRef = useRef<boolean>(false);

  const idx: number = topicIndex(number);
  const color: string | null = topicColor(number);
  const href: string = topicChipHref(number, resolvedKey);
  const cls: string = [
    't-chip',
    codeLike ? 'is-code' : '',
    legacy ? 'is-legacy' : '',
    inferred && !legacy ? 'is-inferred' : '',
    busy ? 'is-busy' : '',
    className || '',
  ].filter(Boolean).join(' ');

  const hoverTitle: string = tip
    || (title
      ? `T${number} · ${title}${legacy ? '（点击载入更早话题）' : ''}`
      : legacy
        ? `打开话题 T${number}（按号查找并载入）`
        : `打开话题 T${number}`);

  const handleClick = (e: React.MouseEvent<HTMLAnchorElement>): void => {
    // 阻止外层可折叠行/可点击容器拦截芯片点击
    e.stopPropagation();
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;

    if (resolvedKey) {
      if (title) rememberTopicHint(resolvedKey, { number, title });
      onAfterClick?.();
      // 桌面 Alt+点击已由 Shell.onShellClickCapture 捕获分屏；普通左键走 <Link> 默认路由
      return;
    }

    // 未命中本地索引的更早话题：原地按需查 /api/topics/by-number/:number 后直接跳转或分屏，不闪中间页
    e.preventDefault();
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    const wantSplit: boolean = e.altKey && Boolean(openInSplit);
    // 加载态延迟 150ms 显示，避免几十毫秒命中的查询闪一下
    busyTimerRef.current = window.setTimeout(() => setBusy(true), 150);
    void fetchTopicByNumber(number)
      .then((res) => {
        if (res.found) {
          mergeCatalogTopicIndex([{ key: res.key, number: res.number }]);
          rememberTopicHint(res.key, { number: res.number, title: res.title || title || '' });
          onAfterClick?.();
          if (wantSplit && res.kind === 'topic' && openInSplit) {
            openInSplit({ kind: 'topic', key: res.key });
            return;
          }
          paneNav(resolvedTopicPath(res));
          return;
        }
        onAfterClick?.();
        paneNav(`/topics/num/${number}`);
      })
      .catch(() => {
        onAfterClick?.();
        paneNav(`/topics/num/${number}`);
      })
      .finally(() => {
        inFlightRef.current = false;
        if (busyTimerRef.current) {
          window.clearTimeout(busyTimerRef.current);
          busyTimerRef.current = 0;
        }
        setBusy(false);
      });
  };

  return (
    <Link
      to={href}
      className={cls}
      title={hoverTitle}
      aria-busy={busy || undefined}
      data-testid={testId || 'topic-chip'}
      data-topic-number={String(number)}
      data-topic-title={title || undefined}
      data-legacy={legacy ? '1' : undefined}
      style={color ? ({ '--tc': `var(--ui-tid-${idx}-fg, ${color})` } as React.CSSProperties) : undefined}
      onClick={handleClick}
      onDoubleClick={(e: React.MouseEvent<HTMLAnchorElement>) => e.stopPropagation()}
    >
      <span className="t-chip-dot" aria-hidden="true" />
      <span className="t-chip-num">T{number}</span>
      {title ? <span className="t-chip-title">{title}</span> : null}
      {badge ? <span className="t-chip-tag">{badge}</span> : null}
    </Link>
  );
};

export interface TopicTextProps {
  /** 待渲染的纯文本 */
  text: string | null | undefined;
  /** 外层已处于 <a> 或 <button> 内时禁用转链，避免非法嵌套交互元素 */
  disabled?: boolean;
  /** 可选纯文本片段自定义渲染（如搜索命中 <mark> 高亮，与 T 号切分无冲突组合） */
  renderPlain?: (part: string, key: number) => React.ReactNode;
}

/**
 * 全站纯文本 T 号自动转链原语：
 * 将纯文本中出现的独立 Txxxx 转为统一 <TopicChip>，不含 T 号时零额外订阅与节点开销。
 */
export const TopicText: React.FC<TopicTextProps> = ({ text, disabled = false, renderPlain }) => {
  if (!text) return null;
  if (disabled || !HAS_TOPIC_NUM_RE.test(text)) {
    return <>{renderPlain ? renderPlain(text, 0) : text}</>;
  }
  const parts = splitTopicText(text);
  return (
    <>
      {parts.map((part, i: number) =>
        part.kind === 'topic' ? (
          <TopicChip key={i} number={part.number} />
        ) : (
          <React.Fragment key={i}>{renderPlain ? renderPlain(part.text, i) : part.text}</React.Fragment>
        ),
      )}
    </>
  );
};

/** 供拆解后的可折叠 div 容器复用的事件过滤：点到内部链接、按钮或拖拽选字时不触发外层折叠/跳转 */
export function isInteractiveClickTarget(target: EventTarget | null): boolean {
  if (target instanceof Element && target.closest('a, button, input, textarea, select, [role="button"]')) {
    return true;
  }
  if (typeof window !== 'undefined') {
    const sel: Selection | null = window.getSelection();
    if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return true;
  }
  return false;
}
