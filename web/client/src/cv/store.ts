import { useSyncExternalStore } from 'react';
import { dropLegacy, pref, setPref } from './lib';

/** 界面小状态：主题、侧栏收起。主题和收起记在本地。手机没有侧栏抽屉（T1022：导航只在底部标签栏，「话题」是一整页） */
interface UiState {
  light: boolean;
  collapsed: boolean;
}
let state: UiState = { light: pref('theme', 'dark') === 'light', collapsed: pref('collapsed', '0') === '1' };
const listeners = new Set<() => void>();
const set = (p: Partial<UiState>): void => {
  state = { ...state, ...p };
  listeners.forEach((l: () => void) => l());
};
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};
export const useUi = (): UiState => useSyncExternalStore(subscribe, () => state);
/** 不订阅地读一次（外壳画 className 时用：换主题不让整个外壳重画，T1081 二期） */
export const getUi = (): UiState => state;
/** 只订阅侧栏收起（外壳顶层不订阅它，只有侧栏那一块重画） */
export const useCollapsed = (): boolean => useSyncExternalStore(subscribe, () => state.collapsed);

/** 浏览器顶栏、状态栏和页面外沿跟着主题（T1002）：theme-color、color-scheme、html 底色 */
const CHROME_BG: Record<'light' | 'dark', string> = { light: '#ffffff', dark: '#07080b' };
export function applyChrome(light: boolean): void {
  if (typeof document === 'undefined') return;
  const bg: string = light ? CHROME_BG.light : CHROME_BG.dark;
  const root: HTMLElement = document.documentElement;
  root.style.colorScheme = light ? 'light' : 'dark';
  root.style.backgroundColor = bg;
  let meta: HTMLMetaElement | null = document.querySelector('meta[name="theme-color"]');
  if (!meta) {
    meta = document.createElement('meta');
    meta.name = 'theme-color';
    document.head.appendChild(meta);
  }
  meta.content = bg;
}

/**
 * 换深浅色（T1081 二期）：当场只给工作台（.cv）换一个 class，不经 React 重画外壳（以前整个 Shell 重画，加 .no-tr 的通配符又让全树样式重算两遍，
 * 实测 INP 656 毫秒）。浏览器顶栏、滚动条（html 的 color-scheme）同一下换：分到两帧以后换，整页要再重算、重画一遍（本地实测首次切浅色慢约 250 毫秒）。
 * 按钮、行的颜色过渡照常起（二三十个元素）：试过两帧内点名这几类不过渡、把起了的过渡逐个走完，切主题本身快约 100 毫秒，
 * 但都让紧接着的下一下（收起侧栏）INP 从约 70 涨到 250 毫秒，不划算
 */
export const setLight = (v: boolean): void => {
  setPref('theme', v ? 'light' : 'dark');
  if (typeof document !== 'undefined') {
    document.querySelectorAll('.cv').forEach((el: Element) => el.classList.toggle('light', v));
    applyChrome(v);
  }
  set({ light: v });
};
export const setCollapsed = (v: boolean): void => {
  setPref('collapsed', v ? '1' : '0');
  set({ collapsed: v });
};

/* 以前的「先放着」只记在这台浏览器上（covey.later）、只改这一端的计数；T647 P1-C3 起并成会告诉 Covey 的「不管了」（dismiss，
 * RecoverBits.tsx DismissButton）。旧缓存打开页面时删掉（lib.ts dropLegacy），不再读 */
try {
  dropLegacy(typeof window === 'undefined' ? null : window.localStorage);
} catch {
  /* 隐私模式 */
}
