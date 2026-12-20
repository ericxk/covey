/**
 * 对话框（Base UI Dialog）。
 */
import type * as React from 'react';
import { Dialog as BaseDialog } from '@base-ui/react/dialog';
import { X } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import { IconButton } from './button';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export function Dialog(props: React.ComponentProps<typeof BaseDialog.Root>): React.ReactElement {
  const pane = usePaneClose(props);
  return (
    <BaseDialog.Root {...props} onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef} />
  );
}

export const DialogTrigger = BaseDialog.Trigger;
export const DialogClose = BaseDialog.Close;
export const DialogTitle = BaseDialog.Title;
export const DialogDescription = BaseDialog.Description;

type DialogSize = 'sm' | 'md' | 'lg' | 'xl' | 'full';

const Z_CLASS = {
  modal: 'z-(--v2-z-modal)',
  viewer: 'z-(--v2-z-viewer)',
  command: 'z-(--v2-z-command)',
} as const;

export type DialogContentProps = WithClassName<React.ComponentProps<typeof BaseDialog.Popup>> & {
  title: React.ReactNode;
  description?: React.ReactNode;
  closable?: boolean;
  size?: DialogSize;
  position?: 'center' | 'top';
  zLayer?: keyof typeof Z_CLASS;
  hideHeader?: boolean;
  noPadding?: boolean;
  backdropClassName?: string;
};

export function DialogContent({
  className,
  backdropClassName,
  title,
  description,
  closable = true,
  size = 'md',
  position = 'center',
  zLayer = 'modal',
  hideHeader = false,
  noPadding = false,
  children,
  ...props
}: DialogContentProps): React.ReactElement {
  const zClass = Z_CLASS[zLayer];
  return (
    <BaseDialog.Portal container={portalContainer}>
      <BaseDialog.Backdrop
        className={cn(
          'v2-dialog-backdrop fixed inset-0 bg-(--v2-scrim) transition-opacity duration-(--v2-dur-size) ease-ui',
          zClass,
          'data-starting-style:opacity-0 data-ending-style:opacity-0 data-ending-style:pointer-events-none motion-reduce:transition-none',
          backdropClassName,
        )}
      />
      <BaseDialog.Popup
        data-slot="dialog"
        data-pos={position}
        data-size={size}
        data-pad={noPadding ? 'none' : 'default'}
        aria-modal="true"
        className={cn('v2-dialog', zClass, 'data-ending-style:pointer-events-none', className)}
        {...props}
      >
        {hideHeader ? (
          <BaseDialog.Title className="sr-only">{title}</BaseDialog.Title>
        ) : (
          <div
            className={
              noPadding
                ? 'flex shrink-0 items-start gap-3 border-b border-line px-5 pt-5 pb-3'
                : 'flex items-start gap-3'
            }
          >
            <div className="min-w-0 flex-1">
              <BaseDialog.Title className="text-[16px] font-semibold leading-6 text-ink">
                {title}
              </BaseDialog.Title>
              {description ? (
                <BaseDialog.Description className="mt-1 text-[14px] text-ink-2">
                  {description}
                </BaseDialog.Description>
              ) : null}
            </div>
            {closable ? (
              <BaseDialog.Close
                render={
                  <IconButton label="关闭" size="sm" className="-mr-1 -mt-1">
                    <X />
                  </IconButton>
                }
              />
            ) : null}
          </div>
        )}
        {hideHeader ? (
          children
        ) : children ? (
          noPadding ? (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{children}</div>
          ) : (
            <div className="mt-4">{children}</div>
          )
        ) : null}
      </BaseDialog.Popup>
    </BaseDialog.Portal>
  );
}

export type DialogFullscreenProps = WithClassName<React.ComponentProps<typeof BaseDialog.Popup>> & {
  title: React.ReactNode;
  zLayer?: keyof typeof Z_CLASS;
  backdropClassName?: string;
};

export function DialogFullscreenContent({
  className,
  backdropClassName,
  title,
  zLayer = 'viewer',
  children,
  ...props
}: DialogFullscreenProps): React.ReactElement {
  const zClass = Z_CLASS[zLayer];
  return (
    <BaseDialog.Portal container={portalContainer}>
      <BaseDialog.Backdrop
        className={cn(
          'v2-dialog-backdrop fixed inset-0 data-ending-style:pointer-events-none',
          zClass,
          backdropClassName,
        )}
      />
      <BaseDialog.Popup
        data-slot="dialog-fullscreen"
        aria-modal="true"
        className={cn('data-ending-style:pointer-events-none', className)}
        {...props}
      >
        <BaseDialog.Title className="sr-only">{title}</BaseDialog.Title>
        {children}
      </BaseDialog.Popup>
    </BaseDialog.Portal>
  );
}

export function DialogFooter({
  className,
  ...props
}: React.ComponentProps<'div'>): React.ReactElement {
  return (
    <div
      className={cn(
        'mt-5 flex flex-row justify-end gap-2 pointer-coarse:flex-col-reverse pointer-coarse:[&>*]:w-full',
        className,
      )}
      {...props}
    />
  );
}
