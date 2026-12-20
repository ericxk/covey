/**
 * 下拉选择（Base UI Select）。
 */
import type * as React from 'react';
import { Select as BaseSelect } from '@base-ui/react/select';
import { CSPProvider } from '@base-ui/react/csp-provider';
import { Check, ChevronDown } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { floatingPopup } from './popover';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export function Select<Value, Multiple extends boolean | undefined = false>({
  modal = false,
  ...props
}: BaseSelect.Root.Props<Value, Multiple>): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <CSPProvider disableStyleElements>
      <BaseSelect.Root<Value, Multiple>
        modal={modal}
        {...props}
        onOpenChange={pane.onOpenChange}
        actionsRef={pane.actionsRef}
      />
    </CSPProvider>
  );
}

export type SelectTriggerProps = WithClassName<
  React.ComponentProps<typeof BaseSelect.Trigger>
> & {
  placeholder?: React.ReactNode;
};

export function SelectTrigger({
  className,
  placeholder,
  ...props
}: SelectTriggerProps): React.ReactElement {
  return (
    <BaseSelect.Trigger
      data-slot="select-trigger"
      className={cn(
        'v2-focus inline-flex h-(--v2-ctl-md) min-w-32 cursor-pointer select-none items-center justify-between gap-2 rounded-ctl bg-field px-3',
        'text-left text-[14px] text-ink transition-colors duration-(--v2-dur-color) hover:bg-hover-2',
        'data-popup-open:bg-hover-2 data-disabled:pointer-events-none data-disabled:opacity-50',
        'pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]',
        className,
      )}
      {...props}
    >
      <BaseSelect.Value
        className="min-w-0 truncate data-placeholder:text-placeholder"
        placeholder={placeholder}
      />
      <BaseSelect.Icon className="flex shrink-0 text-ink-3">
        <ChevronDown className="size-4" />
      </BaseSelect.Icon>
    </BaseSelect.Trigger>
  );
}

export type SelectContentProps = WithClassName<React.ComponentProps<typeof BaseSelect.Popup>> &
  Pick<React.ComponentProps<typeof BaseSelect.Positioner>, 'side' | 'align' | 'sideOffset'>;

export function SelectContent({
  className,
  side = 'bottom',
  align = 'start',
  sideOffset = 6,
  children,
  ...props
}: SelectContentProps): React.ReactElement {
  return (
    <BaseSelect.Portal container={portalContainer}>
      <BaseSelect.Positioner
        side={side}
        align={align}
        sideOffset={sideOffset}
        collisionPadding={8}
        alignItemWithTrigger={false}
        className="z-(--v2-z-popover) outline-none"
      >
        <BaseSelect.Popup
          data-slot="select"
          className={cn(
            floatingPopup,
            'min-w-(--anchor-width) max-w-[calc(100vw-16px)] p-1',
            className,
            'relative inset-auto',
          )}
          {...props}
        >
          <BaseSelect.List className="max-h-(--available-height) overflow-y-auto overscroll-contain">
            {children}
          </BaseSelect.List>
        </BaseSelect.Popup>
      </BaseSelect.Positioner>
    </BaseSelect.Portal>
  );
}

export function SelectItem({
  className,
  children,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseSelect.Item>>): React.ReactElement {
  return (
    <BaseSelect.Item
      className={cn(
        'flex min-h-8 cursor-default select-none items-center gap-2 rounded-chip px-2.5 text-[14px] text-ink outline-none',
        'data-highlighted:bg-hover data-disabled:pointer-events-none data-disabled:opacity-50 pointer-coarse:min-h-(--v2-hit)',
        className,
      )}
      {...props}
    >
      <BaseSelect.ItemText className="min-w-0 flex-1 truncate">{children}</BaseSelect.ItemText>
      <BaseSelect.ItemIndicator className="flex shrink-0">
        <Check className="size-4 text-brand-ink" />
      </BaseSelect.ItemIndicator>
    </BaseSelect.Item>
  );
}
