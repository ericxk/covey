/**
 * 抽屉（Base UI Drawer）：桌面右侧抽屉（side="right"）与手机贴底 Sheet（side="bottom"）。
 */
import * as React from 'react';
import { Drawer as BaseDrawer } from '@base-ui/react/drawer';
import { X } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { IconButton } from './button';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export type DrawerSide = 'left' | 'right' | 'bottom';

const SideContext = React.createContext<DrawerSide>('bottom');

export type DrawerProps = React.ComponentProps<typeof BaseDrawer.Root> & {
  side?: DrawerSide;
};

export function Drawer({ side = 'bottom', ...props }: DrawerProps): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <SideContext.Provider value={side}>
      <BaseDrawer.Root
        swipeDirection={side === 'right' ? 'right' : side === 'left' ? 'left' : 'down'}
        {...props}
        onOpenChange={pane.onOpenChange}
        actionsRef={pane.actionsRef}
      />
    </SideContext.Provider>
  );
}

export const DrawerTrigger = BaseDrawer.Trigger;
export const DrawerClose = BaseDrawer.Close;
export const DrawerTitle = BaseDrawer.Title;
export const DrawerDescription = BaseDrawer.Description;

export type DrawerContentProps = WithClassName<React.ComponentProps<typeof BaseDrawer.Popup>> & {
  title?: React.ReactNode;
  closable?: boolean;
  noPadding?: boolean;
};

export function DrawerContent({
  className,
  title,
  closable,
  noPadding = false,
  children,
  ...props
}: DrawerContentProps): React.ReactElement {
  const side: DrawerSide = React.useContext(SideContext);
  const showClose: boolean = closable ?? (side === 'right' || side === 'left');
  return (
    <BaseDrawer.Portal container={portalContainer}>
      <BaseDrawer.Backdrop className="v2-drawer-backdrop" />
      <BaseDrawer.Viewport className="v2-drawer-viewport" data-side={side}>
        <BaseDrawer.Popup
          data-slot="drawer"
          data-side={side}
          aria-modal="true"
          className={cn('v2-drawer', className)}
          {...props}
        >
          {side === 'bottom' ? <div className="v2-drawer-grip" aria-hidden="true" /> : null}
          {title || showClose ? (
            <div className="flex min-h-12 shrink-0 items-center gap-2 px-4 pt-2">
              {title ? (
                <BaseDrawer.Title className="min-w-0 flex-1 truncate text-[16px] font-semibold text-ink">
                  {title}
                </BaseDrawer.Title>
              ) : (
                <span className="flex-1" />
              )}
              {showClose ? (
                <BaseDrawer.Close
                  render={
                    <IconButton label="关闭" size="sm">
                      <X />
                    </IconButton>
                  }
                />
              ) : null}
            </div>
          ) : null}
          <BaseDrawer.Content
            className={cn(
              'min-h-0 flex-1',
              noPadding
                ? 'flex flex-col overflow-hidden p-0'
                : 'overflow-y-auto overscroll-contain px-4 pb-4 text-[14px] leading-(--v2-lh-body)',
            )}
          >
            {children}
          </BaseDrawer.Content>
        </BaseDrawer.Popup>
      </BaseDrawer.Viewport>
    </BaseDrawer.Portal>
  );
}

export function Sheet(props: Omit<DrawerProps, 'side'>): React.ReactElement {
  return <Drawer {...props} side="bottom" />;
}
export const SheetContent = DrawerContent;
