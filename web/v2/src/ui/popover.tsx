/**
 * 弹出框（Base UI Popover）。
 */
import type * as React from 'react';
import { Popover as BasePopover } from '@base-ui/react/popover';
import { cn, type WithClassName } from './cn';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export function Popover(props: React.ComponentProps<typeof BasePopover.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <BasePopover.Root {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />
  );
}

export const PopoverTrigger = BasePopover.Trigger;
export const PopoverClose = BasePopover.Close;

export const floatingPopup = cn(
  'relative inset-auto origin-(--transform-origin) rounded-card bg-surface text-ink shadow-overlay outline-none',
  'text-[14px] leading-(--v2-lh-body)',
  'transition-[opacity,scale] duration-(--v2-dur-color) ease-ui',
  'data-starting-style:scale-[0.98] data-starting-style:opacity-0 data-ending-style:scale-[0.98] data-ending-style:opacity-0 data-ending-style:pointer-events-none',
  'motion-reduce:transition-none',
);

export type PopoverContentProps = WithClassName<React.ComponentProps<typeof BasePopover.Popup>> &
  Pick<
    React.ComponentProps<typeof BasePopover.Positioner>,
    'side' | 'align' | 'sideOffset' | 'alignOffset' | 'anchor'
  > & {
    title?: React.ReactNode;
  };

export function PopoverContent({
  className,
  side = 'bottom',
  align = 'center',
  sideOffset = 6,
  alignOffset,
  anchor,
  title,
  children,
  ...props
}: PopoverContentProps): React.ReactElement {
  return (
    <BasePopover.Portal container={portalContainer}>
      <BasePopover.Positioner
        side={side}
        align={align}
        sideOffset={sideOffset}
        alignOffset={alignOffset}
        anchor={anchor}
        collisionPadding={8}
        className="z-(--v2-z-popover) outline-none"
      >
        <BasePopover.Popup
          data-slot="popover"
          className={cn(floatingPopup, 'max-w-[calc(100vw-16px)] p-3', className, 'relative inset-auto')}
          {...props}
        >
          {title ? (
            <BasePopover.Title className="mb-2 text-[14px] font-semibold text-ink">
              {title}
            </BasePopover.Title>
          ) : null}
          {children}
        </BasePopover.Popup>
      </BasePopover.Positioner>
    </BasePopover.Portal>
  );
}
