/**
 * 桌面端右侧并排写作栏的工作区级状态库与「单一右侧槽位」互斥协调器：
 * - 保存开关态（open）与拖动后的偏好宽度（widthPx，持久化到 localStorage）；
 * - 开启右侧写作栏时自动收起工作区右侧辅助栏（笔记栏与进度栏统一由 useNoteStore.globalOpen 控制）；
 * - 同步订阅 useNoteStore 与 splitLayout：一旦打开笔记、进度或右侧分屏/CUA 网页签，立刻把写作栏收回底部，
 *   不关闭用户正在看的 CUA/分屏，且草稿与附件留在 composerStore / attachments 中零丢失。
 */
import { create } from 'zustand';
import { setGlobalNoteRailOpen, useNoteStore } from './noteStore';
import {
  getPaneLayout,
  getSplitViewport,
  paneViewOf,
  subscribePaneLayout,
} from './splitLayout';
import {
  clampSideComposerWidth,
  parseStoredSideComposerWidth,
  SIDE_COMPOSER_DEFAULT_W,
  SIDE_COMPOSER_WIDTH_KEY,
} from './sideComposer';

export interface SideComposerStoreState {
  /** 用户当前是否开启了桌面右侧并排写作栏 */
  open: boolean;
  /** 右侧写作栏偏好宽度（px），持久化在本机 */
  widthPx: number;
}

function readStoredWidth(): number {
  if (typeof window === 'undefined') return SIDE_COMPOSER_DEFAULT_W;
  try {
    return parseStoredSideComposerWidth(window.localStorage.getItem(SIDE_COMPOSER_WIDTH_KEY));
  } catch {
    return SIDE_COMPOSER_DEFAULT_W;
  }
}

function writeStoredWidth(widthPx: number): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(SIDE_COMPOSER_WIDTH_KEY, String(Math.round(widthPx)));
  } catch {
    /* 隐私模式静默忽略 */
  }
}

export const useSideComposerStore = create<SideComposerStoreState>(() => ({
  open: false,
  widthPx: readStoredWidth(),
}));

/** 关闭右侧写作栏，收回底部输入框（草稿与附件按 topicKey 保存在独立存储中不受影响） */
export function closeSideComposer(): void {
  if (!useSideComposerStore.getState().open) return;
  useSideComposerStore.setState({ open: false });
}

/**
 * 开关右侧写作栏：
 * - 开启时遵守单一右侧槽位：若当前已处于多窗格分屏（含 CUA 网页签/文档预览），拒绝开启且不关闭用户分屏；
 * - 允许开启时自动收起笔记栏与进度栏（GlobalNoteRail）。
 */
export function setSideComposerOpen(open: boolean, opts: { allowWhenSplit?: boolean } = {}): boolean {
  if (!open) {
    closeSideComposer();
    return false;
  }
  const vp = getSplitViewport();
  const splitActive: boolean = paneViewOf(getPaneLayout(), vp.viewportWidth) === 'split';
  if (splitActive && !opts.allowWhenSplit) {
    closeSideComposer();
    return false;
  }
  if (useNoteStore.getState().globalOpen) {
    setGlobalNoteRailOpen(false);
  }
  if (!useSideComposerStore.getState().open) {
    useSideComposerStore.setState({ open: true });
  }
  return true;
}

/** 更新右侧写作栏宽度（拖动中可设 persist=false 避免高频写盘，松手或键盘步进时持久化） */
export function setSideComposerWidth(wantPx: number, opts: { containerWidth?: number; persist?: boolean } = {}): number {
  const clamped: number = clampSideComposerWidth(wantPx, opts.containerWidth);
  if (useSideComposerStore.getState().widthPx !== clamped) {
    useSideComposerStore.setState({ widthPx: clamped });
  }
  if (opts.persist !== false) {
    writeStoredWidth(clamped);
  }
  return clamped;
}

/** 恢复右侧写作栏默认宽度并持久化 */
export function resetSideComposerWidth(containerWidth?: number): number {
  return setSideComposerWidth(SIDE_COMPOSER_DEFAULT_W, { containerWidth, persist: true });
}

/** 仅单测使用：重置内存态，可选重置为指定宽度 */
export function resetSideComposerStoreForTest(widthPx?: number): void {
  useSideComposerStore.setState({
    open: false,
    widthPx: widthPx !== undefined ? clampSideComposerWidth(widthPx) : readStoredWidth(),
  });
}

// 单一右侧槽位反向互锁 1：只要点开笔记栏或进度栏（GlobalNoteRail.globalOpen -> true），立即把右侧写作栏收回底部
useNoteStore.subscribe((next) => {
  if (next.globalOpen && useSideComposerStore.getState().open) {
    useSideComposerStore.setState({ open: false });
  }
});

// 单一右侧槽位反向互锁 2：只要工作区进入右侧分屏 / CUA 网页签 / 文档预览分屏，立即把右侧写作栏收回底部
subscribePaneLayout(() => {
  if (!useSideComposerStore.getState().open) return;
  const vp = getSplitViewport();
  if (paneViewOf(getPaneLayout(), vp.viewportWidth) === 'split') {
    useSideComposerStore.setState({ open: false });
  }
});
