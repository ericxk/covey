/**
 * 徽标三件套（Badge / StatusBadge / TopicTag）：
 * 仅依赖 @v2/shared 话题色索引，状态词遵循 docs/glossary.md，颜色读取 --v2-* 令牌。
 */
import * as React from 'react';
import { Check, Loader2, RotateCw, X } from 'lucide-react';
import { cva, type VariantProps } from 'class-variance-authority';
import { topicIndex } from '@v2/shared';
import { cn } from './cn';
import { countText, prefersReducedMotion } from './logic';
import './ui.css';

export const badgeVariants = cva(
  'inline-flex h-5 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 text-[12px] font-medium leading-none tabular-nums [&_svg]:size-3',
  {
    variants: {
      tone: {
        neutral: 'bg-hover-2 text-ink-2',
        brand: 'bg-brand-tint text-brand-ink',
        ok: 'bg-ok-tint text-ok-ink',
        warn: 'bg-warn-tint text-warn-ink',
        err: 'bg-err-tint text-err-ink',
      },
    },
    defaultVariants: { tone: 'neutral' },
  },
);

export type BadgeProps = React.ComponentProps<'span'> &
  VariantProps<typeof badgeVariants> & {
    /** 计数（超过 99 写 99+；为 0 时自动降为中性灰） */
    count?: number;
  };

export function Badge({
  className,
  tone,
  count,
  children,
  ...props
}: BadgeProps): React.ReactElement {
  const quiet: boolean = count === 0;
  return (
    <span
      data-slot="badge"
      className={cn(badgeVariants({ tone: quiet ? 'neutral' : tone }), className)}
      {...props}
    >
      {count === undefined ? children : countText(count)}
    </span>
  );
}

export type Status = 'done' | 'failed' | 'waiting' | 'running' | 'idle';

const STATUS_WORD: Record<Status, string> = {
  done: '做完',
  failed: '停住了',
  waiting: '等你',
  running: '在做',
  idle: '空闲',
};

export interface StatusBadgeProps {
  status: Status;
  onRetry?: () => void;
  label?: string;
  className?: string;
}

export function StatusBadge({
  status,
  onRetry,
  label,
  className,
}: StatusBadgeProps): React.ReactElement {
  const [prevStatus, setPrevStatus] = React.useState<Status>(status);
  const [popSeq, setPopSeq] = React.useState<number>(0);
  const [popping, setPopping] = React.useState<boolean>(false);
  const [retrying, setRetrying] = React.useState<boolean>(false);

  if (prevStatus !== status) {
    setPrevStatus(status);
    setRetrying(false);
    if (!prefersReducedMotion()) {
      setPopSeq((n: number) => n + 1);
      setPopping(true);
    }
  }

  React.useEffect(() => {
    if (!popping) return undefined;
    const id: number = window.setTimeout(() => setPopping(false), 320);
    return () => window.clearTimeout(id);
  }, [popping, popSeq]);

  const word: string = label ?? STATUS_WORD[status];
  const shell = cn(
    popping && 'v2-pop',
    'inline-flex size-[22px] shrink-0 items-center justify-center rounded-full [&_svg]:size-3.5',
  );

  if (status === 'failed' && onRetry) {
    return (
      <button
        key={popSeq}
        type="button"
        aria-label={retrying ? '正在重试' : `${word}，点一下重试`}
        disabled={retrying}
        onAnimationEnd={() => setPopping(false)}
        onClick={() => {
          setRetrying(true);
          onRetry();
        }}
        className={cn(
          shell,
          'v2-focus v2-hit cursor-pointer border-0 bg-err text-brand-fg disabled:cursor-default',
          className,
        )}
      >
        {retrying ? <RotateCw className="v2-spin" /> : <X strokeWidth={2.5} />}
      </button>
    );
  }

  const toneClass: Record<Status, string> = {
    done: 'bg-ok text-brand-fg',
    failed: 'bg-err text-brand-fg',
    waiting: 'bg-warn-tint text-warn',
    running: 'bg-brand-tint text-brand-ink',
    idle: 'bg-hover-2 text-ink-3',
  };

  return (
    <span
      key={popSeq}
      role="img"
      aria-label={word}
      onAnimationEnd={() => setPopping(false)}
      className={cn(shell, toneClass[status], className)}
    >
      {status === 'done' ? <Check strokeWidth={2.5} /> : null}
      {status === 'failed' ? <X strokeWidth={2.5} /> : null}
      {status === 'running' ? <Loader2 className="v2-spin" /> : null}
      {status === 'waiting' || status === 'idle' ? (
        <span className="size-2 rounded-full bg-current" />
      ) : null}
    </span>
  );
}

export interface TopicTagProps extends React.ComponentProps<'span'> {
  number: number | null | undefined;
}

export function TopicTag({
  number,
  className,
  style,
  ...props
}: TopicTagProps): React.ReactElement {
  const index: number = topicIndex(number);
  const tint: React.CSSProperties =
    index < 0
      ? {}
      : {
          backgroundColor: `var(--v2-tid-${index}-bg)`,
          color: `var(--v2-tid-${index}-fg)`,
        };
  return (
    <span
      data-slot="topic-tag"
      className={cn(
        'inline-flex h-5 shrink-0 items-center rounded-chip bg-hover-2 px-1.5 font-mono text-[12px] font-medium leading-none text-ink-3 tabular-nums',
        className,
      )}
      style={{ ...tint, ...style }}
      {...props}
    >
      T{number ?? '—'}
    </span>
  );
}
