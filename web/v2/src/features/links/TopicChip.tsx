/**
 * 全站统一话题编号芯片（TopicChip）：
 * - 真实站内 <Link>，支持右键复制、中键/⌘+点击新标签页、桌面 Alt+点击直接并排对照；
 * - 严格不画 12 色随机哈希圆点，避免与全站状态圆点语义冲突；
 * - 未命中本地索引的更早话题支持防连点与 AbortController 卸载清理，手机触控热区 >= 44px。
 */
import * as React from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Loader2 } from 'lucide-react';
import type { HubClient } from '@v2/net';
import { useStore, useTopic, useTopicIdByNumber } from '@v2/store';
import { cn } from '@v2/ui';
import { buildTopicNumberPath, buildTopicPath } from '../../routeTable';
import './features.css';

export interface TopicChipProps {
  number: number;
  topicId?: string;
  title?: string;
  codeLike?: boolean;
  inferred?: boolean;
  badge?: string;
  /** 紧凑行内态：仅显示 T 号（完整标题放悬停提示），避免正文中段被长标题打断。 */
  compact?: boolean;
  /** 点击默认打开右侧上下文抽屉，或直接整页跳转。 */
  clickMode?: 'rail' | 'navigate';
  hubClient?: HubClient;
  className?: string;
  onAfterClick?: () => void;
}

export function TopicChip({
  number,
  topicId: explicitTopicId,
  title: explicitTitle,
  codeLike = false,
  inferred = false,
  badge,
  compact = false,
  clickMode = 'navigate',
  hubClient,
  className,
  onAfterClick,
}: TopicChipProps): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const indexedId = useTopicIdByNumber(number);
  const resolvedId = explicitTopicId || indexedId;
  const topic = useTopic(resolvedId);
  const [loading, setLoading] = React.useState(false);

  const abortRef = React.useRef<AbortController | null>(null);
  const delayTimerRef = React.useRef<number | null>(null);
  const inflightRef = React.useRef(false);

  React.useEffect(() => {
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
      if (delayTimerRef.current !== null) {
        window.clearTimeout(delayTimerRef.current);
        delayTimerRef.current = null;
      }
      inflightRef.current = false;
    };
  }, []);

  const isLegacy = !resolvedId;
  const href = resolvedId ? buildTopicPath(resolvedId) : buildTopicNumberPath(number);
  const displayTitle = explicitTitle ?? topic?.title;
  const displayBadge =
    badge ??
    (inferred
      ? '推断'
      : topic?.custody === 'lead'
        ? '托管'
        : isLegacy
          ? '更早'
          : undefined);

  const openInRail = (
    targetId: string,
    forceSplit: boolean,
    fallback?: { title?: string; summary?: string; tone?: string; custody?: string },
  ): void => {
    const currentRail = store.getRightRail();
    const keepSplit = forceSplit || (currentRail.slot === 'topic_ctx' && currentRail.splitMode);
    const labelTitle = fallback?.title ?? displayTitle;
    store.openRightRail('topic_ctx', targetId, {
      title: `T${number}${labelTitle ? ` · ${labelTitle}` : ' 上下文'}`,
      splitMode: keepSplit,
      meta: { topicNumber: number, fallbackTopic: fallback },
    });
  };

  const handleClick = (e: React.MouseEvent<HTMLAnchorElement>): void => {
    // 保留中键、⌘/Ctrl/Shift 新标签页原生行为
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;

    const forceSplit = e.altKey;
    if (clickMode === 'navigate' && !forceSplit) {
      if (resolvedId) {
        store.openWorkTab({
          id: `topic:${resolvedId}`,
          path: href,
          title: displayTitle || `T${number}`,
          kind: 'topic',
          preview: true,
          topicNumber: number,
        });
      }
      onAfterClick?.();
      return;
    }

    e.preventDefault();
    e.stopPropagation();

    if (resolvedId) {
      openInRail(resolvedId, forceSplit);
      onAfterClick?.();
      return;
    }

    if (!hubClient) {
      navigate(href);
      onAfterClick?.();
      return;
    }

    if (inflightRef.current) return;
    inflightRef.current = true;
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;

    let done = false;
    delayTimerRef.current = window.setTimeout(() => {
      if (!done && !ctrl.signal.aborted) setLoading(true);
    }, 150);

    const cleanup = (): void => {
      done = true;
      inflightRef.current = false;
      if (delayTimerRef.current !== null) {
        window.clearTimeout(delayTimerRef.current);
        delayTimerRef.current = null;
      }
      if (abortRef.current === ctrl) {
        abortRef.current = null;
      }
    };

    hubClient
      .getTopicByNumber(number, ctrl.signal)
      .then((found) => {
        if (ctrl.signal.aborted) return;
        cleanup();
        setLoading(false);
        if (found?.id) {
          openInRail(found.id, forceSplit, {
            title: found.title,
            summary: found.summary,
            tone: found.tone,
            custody: found.custody,
          });
        } else {
          navigate(href);
        }
        onAfterClick?.();
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        cleanup();
        setLoading(false);
        navigate(href);
        onAfterClick?.();
      });
  };

  const tooltipText = displayTitle ? `T${number} ${displayTitle}` : `打开话题 T${number}`;

  return (
    <Link
      to={href}
      title={tooltipText}
      onClick={handleClick}
      data-topic-chip={number}
      data-legacy={isLegacy ? 'true' : undefined}
      className={cn(
        // 视觉胶囊保持紧凑不撑破正文行距，外层触控区通过透明纵向负外距扩展至 >=44px 热区
        'v2-focus group inline-flex max-w-full items-center align-baseline no-underline pointer-coarse:-my-2.5 pointer-coarse:min-h-(--v2-hit)',
        className,
      )}
    >
      <span
        className={cn(
          'inline-flex max-w-full items-center gap-1 rounded-chip border px-1.5 py-0.5 text-[12px] font-medium leading-tight transition-colors duration-(--v2-dur-color) pointer-coarse:px-2',
          codeLike
            ? 'border-line-strong bg-inset font-mono text-ink group-hover:border-brand-line group-hover:bg-brand-tint group-hover:text-brand-ink'
            : isLegacy
              ? 'border-dashed border-line-strong bg-page text-ink-2 group-hover:border-brand-line group-hover:bg-brand-tint group-hover:text-brand-ink'
              : 'border-line-strong bg-surface text-ink group-hover:border-brand-line group-hover:bg-brand-tint group-hover:text-brand-ink',
        )}
      >
        {loading ? <Loader2 className="v2-spin size-3 shrink-0 text-brand-ink" /> : null}
        <span className="shrink-0 font-mono tabular-nums text-brand-ink">T{number}</span>
        {!compact && displayTitle ? (
          <span className="max-w-[160px] truncate font-normal text-ink-2">{displayTitle}</span>
        ) : null}
        {!compact && displayBadge ? (
          <span className="shrink-0 rounded-[4px] bg-inset px-1 py-0.5 text-[10px] font-medium text-ink-3">
            {displayBadge}
          </span>
        ) : null}
      </span>
    </Link>
  );
}
