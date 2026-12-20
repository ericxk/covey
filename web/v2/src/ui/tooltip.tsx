/**
 * 悬停提示（Base UI Tooltip）。
 */
import type * as React from 'react';
import { Tooltip as BaseTooltip } from '@base-ui/react/tooltip';
import { cn } from './cn';
import { portalContainer, usePaneClose } from './portal';
import './ui.css';

export function TooltipProvider({
  delay = 500,
  ...props
}: React.ComponentProps<typeof BaseTooltip.Provider>): React.ReactElement {
  return <BaseTooltip.Provider delay={delay} {...props} />;
}

export interface TooltipProps {
  content: React.ReactNode;
  children: React.ReactElement;
  side?: React.ComponentProps<typeof BaseTooltip.Positioner>['side'];
  align?: React.ComponentProps<typeof BaseTooltip.Positioner>['align'];
  className?: string;
}

export function Tooltip({
  content,
  children,
  side = 'top',
  align = 'center',
  className,
}: TooltipProps): React.ReactElement {
  const pane = usePaneClose<BaseTooltip.Root.ChangeEventDetails, BaseTooltip.Root.Actions>({});
  if (content === null || content === undefined || content === '') return children;
  return (
    <BaseTooltip.Root onOpenChange={pane.onOpenChange} actionsRef={pane.actionsRef}>
      <BaseTooltip.Trigger render={children} />
      <BaseTooltip.Portal container={portalContainer}>
        <BaseTooltip.Positioner
          side={side}
          align={align}
          sideOffset={6}
          collisionPadding={8}
          className="z-(--v2-z-tooltip)"
        >
          <BaseTooltip.Popup
            data-slot="tooltip"
            className={cn(
              'max-w-72 origin-(--transform-origin) rounded-chip bg-pri px-2 py-1 text-[12px] leading-[18px] text-pri-fg shadow-raised',
              'transition-[opacity,scale] duration-(--v2-dur-color) ease-ui',
              'data-starting-style:scale-[0.98] data-starting-style:opacity-0 data-ending-style:opacity-0 data-instant:duration-0',
              'motion-reduce:transition-none',
              className,
              'relative inset-auto',
            )}
          >
            {content}
          </BaseTooltip.Popup>
        </BaseTooltip.Positioner>
      </BaseTooltip.Portal>
    </BaseTooltip.Root>
  );
}
