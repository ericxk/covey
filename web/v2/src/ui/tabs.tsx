/**
 * 页签（Base UI Tabs）与分段选择（Segmented）。
 */
import * as React from 'react';
import { Tabs as BaseTabs } from '@base-ui/react/tabs';
import { ToggleGroup } from '@base-ui/react/toggle-group';
import { Toggle } from '@base-ui/react/toggle';
import { cn, type WithClassName } from './cn';
import { segmentedPick } from './logic';
import './ui.css';

export function Tabs({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseTabs.Root>>): React.ReactElement {
  return <BaseTabs.Root className={cn('flex min-w-0 flex-col', className)} {...props} />;
}

export function TabsList({
  className,
  children,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseTabs.List>>): React.ReactElement {
  return (
    <BaseTabs.List
      className={cn('relative z-0 flex min-w-0 items-center gap-1 border-b border-line', className)}
      {...props}
    >
      {children}
      <BaseTabs.Indicator
        className={cn(
          'absolute bottom-[-1px] left-0 h-0.5 w-(--active-tab-width) translate-x-(--active-tab-left) rounded-full bg-ink',
          'transition-[translate,width] duration-(--v2-dur-size) ease-ui motion-reduce:transition-none',
        )}
      />
    </BaseTabs.List>
  );
}

export function Tab({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseTabs.Tab>>): React.ReactElement {
  return (
    <BaseTabs.Tab
      className={cn(
        'v2-focus flex h-(--v2-ctl-lg) cursor-pointer select-none items-center gap-1.5 whitespace-nowrap border-0 bg-transparent px-2',
        'text-[14px] font-medium text-ink-3 transition-colors duration-(--v2-dur-color) hover:text-ink-2',
        'data-active:text-ink data-disabled:pointer-events-none data-disabled:opacity-50 pointer-coarse:h-(--v2-hit)',
        '[&_svg]:size-4',
        className,
      )}
      {...props}
    />
  );
}

export function TabsPanel({
  className,
  ...props
}: WithClassName<React.ComponentProps<typeof BaseTabs.Panel>>): React.ReactElement {
  return <BaseTabs.Panel className={cn('min-h-0 outline-none', className)} {...props} />;
}

export interface SegmentedItem<V extends string> {
  value: V;
  label: React.ReactNode;
  disabled?: boolean;
}

export interface SegmentedProps<V extends string>
  extends Omit<
    React.ComponentProps<typeof ToggleGroup>,
    'value' | 'defaultValue' | 'onValueChange' | 'className' | 'children' | 'multiple'
  > {
  value: V;
  onValueChange: (value: V) => void;
  items: readonly SegmentedItem<V>[];
  label: string;
  size?: 'sm' | 'md';
  className?: string;
}

export function Segmented<V extends string>({
  value,
  onValueChange,
  items,
  label,
  size = 'md',
  className,
  ...props
}: SegmentedProps<V>): React.ReactElement {
  const box = React.useRef<HTMLDivElement | null>(null);
  const [thumb, setThumb] = React.useState<{ left: number; width: number } | null>(null);
  React.useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    const measure = (): void => {
      const on: HTMLElement | null = el.querySelector<HTMLElement>('[data-pressed]');
      setThumb(on ? { left: on.offsetLeft, width: on.offsetWidth } : null);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [value, items]);

  return (
    <ToggleGroup
      {...props}
      ref={box}
      aria-label={label}
      value={[value]}
      onValueChange={(next: string[]) => {
        const picked: string | null = segmentedPick(next, value);
        if (picked !== null) onValueChange(picked as V);
      }}
      className={cn(
        'relative isolate inline-flex min-w-0 items-center rounded-ctl bg-field p-0.5',
        className,
      )}
    >
      {thumb ? (
        <span
          aria-hidden="true"
          className="absolute inset-y-0.5 left-0 -z-10 rounded-[8px] bg-surface shadow-btn transition-[translate,width] duration-(--v2-dur-size) ease-ui motion-reduce:transition-none"
          style={{ width: thumb.width, translate: `${thumb.left}px 0` }}
        />
      ) : null}
      {items.map((item) => (
        <Toggle
          key={item.value}
          value={item.value}
          disabled={item.disabled}
          className={cn(
            'v2-focus flex cursor-pointer select-none items-center justify-center whitespace-nowrap rounded-[8px] border-0 bg-transparent font-medium text-ink-2',
            'transition-colors duration-(--v2-dur-color) hover:text-ink data-pressed:text-ink data-disabled:pointer-events-none data-disabled:opacity-50',
            size === 'sm' ? 'h-6 px-2.5 text-[12px]' : 'h-7 px-3 text-[14px]',
            'pointer-coarse:h-(--v2-hit) pointer-coarse:px-4',
          )}
        >
          {item.label}
        </Toggle>
      ))}
    </ToggleGroup>
  );
}
