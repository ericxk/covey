/**
 * 外观主题（浅色 / 深色 / 跟随系统）与界面密度（舒适 / 紧凑）纯工具函数：
 * - 与 index.html 首屏防闪脚本共用 covey.v2.theme 与 covey.v2.density 键名；
 * - 所有本地读取均做异常隔离，受限或无痕环境平滑退回默认值。
 */
import type { DensityMode, ThemeMode, ThemePreference } from '@v2/store';

export const THEME_STORAGE_KEY = 'covey.v2.theme' as const;
export const DENSITY_STORAGE_KEY = 'covey.v2.density' as const;

export function parseThemePreference(raw: string | null | undefined): ThemePreference {
  if (raw === 'dark' || raw === 'light' || raw === 'system') return raw;
  return 'light';
}

export function parseDensityMode(raw: string | null | undefined): DensityMode {
  return raw === 'compact' ? 'compact' : 'comfortable';
}

export function detectSystemPrefersDark(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
  );
}

export function resolveEffectiveTheme(
  pref: ThemePreference,
  systemPrefersDark: boolean = detectSystemPrefersDark(),
): ThemeMode {
  if (pref === 'dark') return 'dark';
  if (pref === 'light') return 'light';
  return systemPrefersDark ? 'dark' : 'light';
}

export function readStoredThemePreference(): ThemePreference {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === 'dark' || saved === 'light' || saved === 'system') {
        return saved;
      }
    }
  } catch {
    /* ignore storage failures */
  }
  if (typeof document !== 'undefined' && document.documentElement.dataset.theme === 'dark') {
    return 'dark';
  }
  return 'light';
}

export function readStoredDensityMode(): DensityMode {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return parseDensityMode(window.localStorage.getItem(DENSITY_STORAGE_KEY));
    }
  } catch {
    /* ignore storage failures */
  }
  if (typeof document !== 'undefined' && document.documentElement.dataset.density === 'compact') {
    return 'compact';
  }
  return 'comfortable';
}

export function applyThemeToDocument(
  pref: ThemePreference,
  resolved: ThemeMode,
  options?: { persist?: boolean },
): void {
  if (typeof document !== 'undefined') {
    const bg = resolved === 'dark' ? '#111214' : '#F7F7F5';
    const root = document.documentElement;
    root.dataset.theme = resolved;
    root.style.colorScheme = resolved;
    root.style.backgroundColor = bg;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', bg);
  }
  if (options?.persist === false) return;
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(THEME_STORAGE_KEY, pref);
    }
  } catch {
    /* ignore storage failures */
  }
}

export function applyDensityToDocument(
  density: DensityMode,
  options?: { persist?: boolean },
): void {
  if (typeof document !== 'undefined') {
    document.documentElement.dataset.density = density;
  }
  if (options?.persist === false) return;
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(DENSITY_STORAGE_KEY, density);
    }
  } catch {
    /* ignore storage failures */
  }
}
