/**
 * v2/src/ui 拼类名用的 cn：clsx 组合 + tailwind-merge 合并同类语义工具类。
 */
import { clsx, type ClassValue } from 'clsx';
import { extendTailwindMerge } from 'tailwind-merge';

const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      color: [
        'page',
        'canvas',
        'surface',
        'inset',
        'field',
        'hover',
        'hover-2',
        'line',
        'line-strong',
        'ink',
        'ink-2',
        'ink-3',
        'placeholder',
        'brand',
        'brand-hover',
        'brand-fg',
        'brand-tint',
        'brand-line',
        'brand-ink',
        'owner-bg',
        'owner-line',
        'pri',
        'pri-fg',
        'danger',
        'danger-fg',
        'ok',
        'ok-ink',
        'ok-tint',
        'warn',
        'warn-ink',
        'warn-tint',
        'err',
        'err-ink',
        'err-tint',
      ],
      shadow: ['hairline', 'btn', 'card', 'raised', 'overlay', 'filled'],
      radius: ['chip', 'ctl', 'card', 'capsule'],
      ease: ['ui', 'ui-slide'],
    },
  },
});

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** 对外 className 统一收字符串，组件内部先合并默认类。 */
export type WithClassName<P> = Omit<P, 'className'> & { className?: string };
