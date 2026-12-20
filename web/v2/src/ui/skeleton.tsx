import type * as React from 'react';
import { cn } from './cn';

export function Skeleton({
  className,
  ...props
}: React.ComponentProps<'div'>): React.ReactElement {
  return (
    <div
      data-slot="skeleton"
      className={cn('animate-pulse rounded-ctl bg-inset', className)}
      {...props}
    />
  );
}
