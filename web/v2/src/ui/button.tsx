/**
 * 按钮与图标按钮（Base UI Button，方案 A 静默舱令牌）。
 */
import type * as React from 'react';
import { Button as BaseButton } from '@base-ui/react/button';
import { cva, type VariantProps } from 'class-variance-authority';
import { cn, type WithClassName } from './cn';
import './ui.css';

export const buttonVariants = cva(
  [
    'v2-focus relative inline-flex shrink-0 cursor-pointer select-none items-center justify-center gap-1.5 whitespace-nowrap',
    'rounded-full border-0 font-medium leading-none',
    'transition-[background-color,color,box-shadow,transform,opacity] duration-(--v2-dur-color) ease-ui',
    'active:scale-[0.96] active:opacity-100 motion-reduce:active:scale-100',
    'data-disabled:pointer-events-none data-disabled:opacity-50',
    '[&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0',
  ].join(' '),
  {
    variants: {
      variant: {
        brand: 'bg-brand text-brand-fg shadow-filled hover:bg-brand-hover',
        solid: 'bg-pri text-pri-fg shadow-filled hover:opacity-90',
        secondary: 'bg-surface text-ink shadow-btn hover:bg-inset data-popup-open:bg-hover',
        ghost: 'bg-hover-2 text-ink hover:bg-line-strong data-popup-open:bg-line-strong',
        quiet:
          'bg-transparent text-ink-2 hover:bg-hover hover:text-ink data-popup-open:bg-hover data-popup-open:text-ink',
        danger: 'bg-danger text-danger-fg shadow-filled hover:opacity-90',
      },
      size: {
        sm: 'h-(--v2-ctl-sm) px-3 text-[12px] pointer-coarse:h-(--v2-hit) pointer-coarse:px-4 pointer-coarse:text-[14px]',
        md: 'h-(--v2-ctl-md) px-4 text-[14px] pointer-coarse:h-(--v2-hit)',
        lg: 'h-(--v2-ctl-lg) px-5 text-[14px] pointer-coarse:h-(--v2-hit)',
      },
    },
    defaultVariants: { variant: 'secondary', size: 'md' },
  },
);

export type ButtonProps = WithClassName<React.ComponentProps<typeof BaseButton>> &
  VariantProps<typeof buttonVariants>;

export function Button({ className, variant, size, ...props }: ButtonProps): React.ReactElement {
  return (
    <BaseButton
      data-slot="button"
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  );
}

export const iconButtonVariants = cva(
  [
    'v2-focus v2-hit relative inline-flex shrink-0 cursor-pointer select-none items-center justify-center rounded-ctl border-0',
    'transition-[background-color,color,transform] duration-(--v2-dur-color) ease-ui',
    'active:scale-[0.96] active:opacity-100 motion-reduce:active:scale-100',
    'data-disabled:pointer-events-none data-disabled:opacity-50',
    '[&_svg]:pointer-events-none [&_svg]:shrink-0',
  ].join(' '),
  {
    variants: {
      variant: {
        quiet:
          'bg-transparent text-ink-2 hover:bg-hover hover:text-ink data-popup-open:bg-hover data-popup-open:text-ink',
        ghost: 'bg-hover-2 text-ink hover:bg-line-strong',
        secondary: 'bg-surface text-ink shadow-btn hover:bg-inset',
      },
      size: {
        sm: 'size-(--v2-ctl-sm) [&_svg]:size-4',
        md: 'size-(--v2-ctl-md) [&_svg]:size-4',
        lg: 'size-(--v2-ctl-lg) [&_svg]:size-5',
      },
    },
    defaultVariants: { variant: 'quiet', size: 'md' },
  },
);

export type IconButtonProps = WithClassName<
  Omit<React.ComponentProps<typeof BaseButton>, 'aria-label'>
> &
  VariantProps<typeof iconButtonVariants> & {
    label: string;
  };

export function IconButton({
  className,
  variant,
  size,
  label,
  ...props
}: IconButtonProps): React.ReactElement {
  return (
    <BaseButton
      data-slot="icon-button"
      aria-label={label}
      className={cn(iconButtonVariants({ variant, size }), className)}
      {...props}
    />
  );
}
