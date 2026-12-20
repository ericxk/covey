/**
 * 折叠面板（Base UI Collapsible）。
 */
import type * as React from 'react';
import { Collapsible as BaseCollapsible } from '@base-ui/react/collapsible';
import { ChevronRight } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import './ui.css';

export const Collapsible = BaseCollapsible.Root;

export function CollapsibleTrigger({
  className,
  children,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseCollapsible.Trigger>>): React.ReactElement {
  return (
    <BaseCollapsible.Trigger
      className={cn(
        'group v2-focus inline-flex min-h-7 cursor-pointer select-none items-center gap-1 rounded-chip border-0 bg-transparent px-1 text-[12px] text-ink-3',
        'transition-colors duration-(--v2-dur-color) hover:text-ink-2 data-panel-open:text-ink-2 pointer-coarse:min-h-(--v2-hit)',
        className,
      )}
      {...props}
    >
      <ChevronRight
        aria-hidden="true"
        className="size-3.5 shrink-0 transition-transform duration-(--v2-dur-color) ease-ui group-data-panel-open:rotate-90 motion-reduce:transition-none"
      />
      {children}
    </BaseCollapsible.Trigger>
  );
}

export function CollapsiblePanel({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseCollapsible.Panel>>): React.ReactElement {
  return (
    <BaseCollapsible.Panel
      className={cn(
        'h-(--collapsible-panel-height) overflow-hidden transition-[height] duration-(--v2-dur-fold) ease-ui',
        'data-starting-style:h-0 data-ending-style:h-0 motion-reduce:transition-none',
        className,
      )}
      {...props}
    />
  );
}
