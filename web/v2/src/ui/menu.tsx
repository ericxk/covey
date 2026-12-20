/**
 * 菜单（Base UI Menu）。
 */
import type * as React from 'react';
import { Menu as BaseMenu } from '@base-ui/react/menu';
import { Check } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { floatingPopup } from './popover';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export function Menu({
  modal = false,
  ...props
}: React.ComponentProps<typeof BaseMenu.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <BaseMenu.Root
      {...props}
      modal={modal}
      onOpenChange={pane.onOpenChange}
      actionsRef={pane.actionsRef}
    />
  );
}

export const MenuTrigger = BaseMenu.Trigger;
export const MenuGroup = BaseMenu.Group;
export const MenuRadioGroup = BaseMenu.RadioGroup;

export type MenuContentProps = WithClassName<React.ComponentProps<typeof BaseMenu.Popup>> &
  Pick<
    React.ComponentProps<typeof BaseMenu.Positioner>,
    'side' | 'align' | 'sideOffset' | 'alignOffset' | 'anchor' | 'positionMethod'
  >;

export function MenuContent({
  className,
  side = 'bottom',
  align = 'start',
  sideOffset = 6,
  alignOffset,
  anchor,
  positionMethod,
  ...props
}: MenuContentProps): React.ReactElement {
  return (
    <BaseMenu.Portal container={portalContainer}>
      <BaseMenu.Positioner
        side={side}
        align={align}
        sideOffset={sideOffset}
        alignOffset={alignOffset}
        anchor={anchor}
        positionMethod={positionMethod}
        collisionPadding={8}
        className="z-(--v2-z-popover) outline-none"
      >
        <BaseMenu.Popup
          data-slot="menu"
          className={cn(
            floatingPopup,
            'min-w-40 max-w-[calc(100vw-16px)] p-1',
            className,
            'relative inset-auto',
          )}
          {...props}
        />
      </BaseMenu.Positioner>
    </BaseMenu.Portal>
  );
}

const itemClass = cn(
  'flex min-h-8 w-full cursor-default select-none items-center gap-2 rounded-chip px-2.5 text-left text-[14px] text-ink outline-none',
  'data-highlighted:bg-hover data-disabled:pointer-events-none data-disabled:opacity-50',
  'pointer-coarse:min-h-(--v2-hit) [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-ink-3',
);

export type MenuItemProps = WithClassName<React.ComponentProps<typeof BaseMenu.Item>> & {
  tone?: 'default' | 'danger';
  hint?: React.ReactNode;
};

export function MenuItem({
  className,
  tone = 'default',
  hint,
  children,
  ...props
}: MenuItemProps): React.ReactElement {
  return (
    <BaseMenu.Item
      className={cn(
        itemClass,
        tone === 'danger' && 'text-err-ink [&_svg]:text-err-ink',
        className,
      )}
      {...props}
    >
      {children}
      {hint ? <span className="ml-auto pl-4 text-[12px] text-ink-3">{hint}</span> : null}
    </BaseMenu.Item>
  );
}

export function MenuCheckboxItem({
  className,
  children,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseMenu.CheckboxItem>>): React.ReactElement {
  return (
    <BaseMenu.CheckboxItem className={cn(itemClass, 'pr-8', className)} {...props}>
      {children}
      <BaseMenu.CheckboxItemIndicator className="ml-auto flex">
        <Check className="text-brand-ink" />
      </BaseMenu.CheckboxItemIndicator>
    </BaseMenu.CheckboxItem>
  );
}

export function MenuRadioItem({
  className,
  children,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseMenu.RadioItem>>): React.ReactElement {
  return (
    <BaseMenu.RadioItem className={cn(itemClass, className)} {...props}>
      {children}
      <BaseMenu.RadioItemIndicator className="ml-auto flex">
        <Check className="text-brand-ink" />
      </BaseMenu.RadioItemIndicator>
    </BaseMenu.RadioItem>
  );
}

export function MenuLabel({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseMenu.GroupLabel>>): React.ReactElement {
  return (
    <BaseMenu.GroupLabel
      className={cn('px-2.5 pb-1 pt-2 text-[12px] text-ink-3', className)}
      {...props}
    />
  );
}

export function MenuSeparator({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseMenu.Separator>>): React.ReactElement {
  return <BaseMenu.Separator className={cn('mx-2 my-1 h-px bg-line', className)} {...props} />;
}
