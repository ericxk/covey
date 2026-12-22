/**
 * 顶/底栏轻量外观与密度浮层（AppearancePopover）：
 * - 不离开当前话题与草稿即可即时切换：浅色 / 深色 / 跟随系统，以及 舒适 / 紧凑 密度；
 * - 桌面端贴触发钮弹出小浮层，手机端切换为全宽贴底抽屉（Bottom Sheet），全部保底 44px 触控热区。
 */
import * as React from 'react';
import { Monitor, Moon, SlidersHorizontal, Sun } from 'lucide-react';
import {
  useShellUi,
  useStore,
  type DensityMode,
  type ThemePreference,
} from '@v2/store';
import {
  cn,
  Drawer,
  DrawerContent,
  DrawerTitle,
  DrawerTrigger,
  Popover,
  PopoverContent,
  PopoverTrigger,
  switchTheme,
} from '@v2/ui';
import {
  applyDensityToDocument,
  applyThemeToDocument,
  resolveEffectiveTheme,
} from './appearance';

const THEME_OPTIONS: readonly {
  value: ThemePreference;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}[] = [
  { value: 'light', label: '浅色', icon: Sun },
  { value: 'dark', label: '深色', icon: Moon },
  { value: 'system', label: '跟随系统', icon: Monitor },
];

const DENSITY_OPTIONS: readonly {
  value: DensityMode;
  label: string;
  hint: string;
}[] = [
  { value: 'comfortable', label: '舒适', hint: '标准行距与留白，适合长时间阅读' },
  { value: 'compact', label: '紧凑', hint: '收紧列表与卡片内边距，同屏容纳更多内容' },
];

function useIsMobileViewport(): boolean {
  const read = (): boolean =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(max-width: 767px)').matches;
  const [mobile, setMobile] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(max-width: 767px)');
    const sync = (): void => setMobile(mq.matches);
    sync();
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);
  return mobile;
}

export interface AppearancePopoverProps {
  /** 触发外观变体：'sidebar' 用于桌面左下角底栏，'topbar' 用于顶栏/手机快捷图标按钮。 */
  placement: 'sidebar' | 'topbar';
  className?: string;
}

export const AppearancePopover = React.memo(function AppearancePopover({
  placement,
  className,
}: AppearancePopoverProps): React.ReactElement {
  const store = useStore();
  const ui = useShellUi();
  const isMobile = useIsMobileViewport();
  const [open, setOpen] = React.useState(false);

  const handleSelectTheme = (pref: ThemePreference): void => {
    const resolved = resolveEffectiveTheme(pref);
    switchTheme(() => {
      applyThemeToDocument(pref, resolved);
      store.setThemePreference(pref, resolved);
    });
  };

  const handleSelectDensity = (density: DensityMode): void => {
    applyDensityToDocument(density);
    store.setDensity(density);
  };

  const ThemeIcon =
    ui.themePreference === 'system'
      ? Monitor
      : ui.theme === 'dark'
        ? Moon
        : Sun;

  const panelBody = (
    <div data-appearance-panel="true" className="flex flex-col gap-3.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-semibold text-ink">外观与密度</span>
        <span className="text-[11px] text-ink-3">
          {ui.themePreference === 'system'
            ? `跟随系统（当前${ui.theme === 'dark' ? '深色' : '浅色'}）`
            : ui.theme === 'dark'
              ? '深色'
              : '浅色'}
          {' · '}
          {ui.density === 'compact' ? '紧凑' : '舒适'}
        </span>
      </div>

      {/* 主题三段切换：浅色 / 深色 / 跟随系统 */}
      <div className="flex flex-col gap-1.5">
        <span className="text-[11.5px] font-medium text-ink-3">外观模式</span>
        <div
          role="radiogroup"
          aria-label="外观模式"
          className="grid grid-cols-3 gap-1 rounded-[12px] bg-inset p-1"
        >
          {THEME_OPTIONS.map((opt) => {
            const Icon = opt.icon;
            const active = ui.themePreference === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                role="radio"
                aria-checked={active}
                data-theme-option={opt.value}
                onClick={() => handleSelectTheme(opt.value)}
                className={cn(
                  'v2-focus inline-flex min-h-8 cursor-pointer items-center justify-center gap-1 rounded-[9px] border-0 px-1.5 py-1 text-[12px] font-medium whitespace-nowrap transition-colors max-md:min-h-11',
                  active
                    ? 'bg-surface text-ink shadow-hairline'
                    : 'bg-transparent text-ink-2 hover:text-ink',
                )}
              >
                <Icon className="size-3.5 shrink-0" />
                <span>{opt.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 界面密度切换：舒适 / 紧凑 */}
      <div className="flex flex-col gap-1.5">
        <span className="text-[11.5px] font-medium text-ink-3">界面密度</span>
        <div
          role="radiogroup"
          aria-label="界面密度"
          className="grid grid-cols-2 gap-1 rounded-[12px] bg-inset p-1"
        >
          {DENSITY_OPTIONS.map((opt) => {
            const active = ui.density === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                role="radio"
                aria-checked={active}
                data-density-option={opt.value}
                onClick={() => handleSelectDensity(opt.value)}
                className={cn(
                  'v2-focus inline-flex min-h-8 cursor-pointer items-center justify-center gap-1.5 rounded-[9px] border-0 px-2.5 py-1 text-[12px] font-medium transition-colors max-md:min-h-11',
                  active
                    ? 'bg-surface text-ink shadow-hairline'
                    : 'bg-transparent text-ink-2 hover:text-ink',
                )}
              >
                <span>{opt.label}</span>
              </button>
            );
          })}
        </div>
        <p className="m-0 text-[11.5px] leading-snug text-ink-3">
          {DENSITY_OPTIONS.find((item) => item.value === ui.density)?.hint}
        </p>
      </div>
    </div>
  );

  const triggerButton =
    placement === 'sidebar' ? (
      <button
        type="button"
        data-appearance-trigger="true"
        aria-label="外观与密度设置"
        title="切换浅色/深色/跟随系统与界面密度"
        className={cn(
          'v2-focus v2-hit inline-flex min-h-7 shrink-0 cursor-pointer items-center gap-1.5 rounded-[7px] border-0 bg-transparent px-2 text-[12px] text-ink-2 transition-colors hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)',
          className,
        )}
      >
        <ThemeIcon className="size-3.5 shrink-0" />
        <span>外观</span>
      </button>
    ) : (
      <button
        type="button"
        data-appearance-trigger="true"
        aria-label="外观与密度设置"
        title="外观与密度"
        className={cn(
          'v2-focus v2-hit inline-flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-ctl border-0 bg-transparent text-ink-2 transition-colors hover:bg-hover hover:text-ink md:size-7',
          className,
        )}
      >
        <SlidersHorizontal className="size-4" />
      </button>
    );

  if (isMobile) {
    return (
      <Drawer side="bottom" open={open} onOpenChange={setOpen}>
        <DrawerTrigger render={triggerButton} />
        <DrawerContent noPadding closable={false} className="rounded-t-[22px]">
          <DrawerTitle className="sr-only">外观与密度设置</DrawerTitle>
          <div className="px-4 pt-3 pb-6">{panelBody}</div>
        </DrawerContent>
      </Drawer>
    );
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={triggerButton} />
      <PopoverContent
        side={placement === 'sidebar' ? 'top' : 'bottom'}
        align={placement === 'sidebar' ? 'start' : 'end'}
        sideOffset={8}
        className="w-[320px] rounded-[18px] border border-line p-3.5"
      >
        {panelBody}
      </PopoverContent>
    </Popover>
  );
});
