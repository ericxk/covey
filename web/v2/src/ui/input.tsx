/**
 * 输入框（Base UI Input）与开关（Base UI Switch）。
 */
import type * as React from 'react';
import { Input as BaseInput } from '@base-ui/react/input';
import { Switch as BaseSwitch } from '@base-ui/react/switch';
import { Search } from 'lucide-react';
import { cn, type WithClassName } from './cn';
import './ui.css';

export type InputProps = WithClassName<React.ComponentProps<typeof BaseInput>> & {
  variant?: 'default' | 'search';
};

const fieldClass = cn(
  'h-(--v2-ctl-md) w-full min-w-0 rounded-ctl border-0 bg-field px-3 text-[14px] text-ink outline-none',
  'shadow-[inset_0_0_0_1px_transparent] transition-[box-shadow,background-color] duration-(--v2-dur-color) ease-ui',
  'placeholder:text-placeholder hover:bg-hover-2',
  'focus-visible:bg-surface focus-visible:shadow-[inset_0_0_0_1px_var(--v2-ring),0_0_0_3px_var(--v2-accent-tint)]',
  'data-disabled:pointer-events-none data-disabled:opacity-50 data-invalid:shadow-[inset_0_0_0_1px_var(--v2-err)]',
  'pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]',
);

export function Input({
  className,
  variant = 'default',
  ...props
}: InputProps): React.ReactElement {
  if (variant === 'search') {
    return (
      <span className={cn('relative flex min-w-0 items-center', className)}>
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute left-3 size-4 text-ink-3"
        />
        <BaseInput data-slot="input" type="search" className={cn(fieldClass, 'pl-9')} {...props} />
      </span>
    );
  }
  return <BaseInput data-slot="input" className={cn(fieldClass, className)} {...props} />;
}

export function Switch({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseSwitch.Root>>): React.ReactElement {
  return (
    <BaseSwitch.Root
      data-slot="switch"
      className={cn(
        'v2-focus v2-hit relative inline-flex h-5 w-8 shrink-0 cursor-pointer items-center rounded-full border-0 bg-line-strong p-0.5',
        'transition-colors duration-(--v2-dur-color) ease-ui data-checked:bg-brand',
        'data-disabled:pointer-events-none data-disabled:opacity-50',
        className,
      )}
      {...props}
    >
      <BaseSwitch.Thumb
        className={cn(
          'block size-4 rounded-full bg-brand-fg shadow-btn',
          'transition-transform duration-(--v2-dur-size) ease-ui data-checked:translate-x-3 motion-reduce:transition-none',
        )}
      />
    </BaseSwitch.Root>
  );
}
