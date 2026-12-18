/** 全局一键反馈弹层状态（桌面 Dialog / 手机 Sheet）：任何入口零 prop 透传唤起并带入话题/失败轮上下文 */
import { useSyncExternalStore } from 'react';
import type { FeedbackCategory } from '@shared/api.interface';

export type FeedbackDialogTab = 'submit' | 'list';

export interface FeedbackOpenIntent {
  tab?: FeedbackDialogTab;
  topicKey?: string;
  topicLabel?: string;
  jobId?: number;
  category?: FeedbackCategory;
  /** 是否明确由具体入口（如失败轮「反馈这个问题」）指定了上下文；为 false 时弹窗自动检测当前聚焦页话题 */
  explicitContext?: boolean;
}

export interface FeedbackDialogSnapshot {
  open: boolean;
  seq: number;
  tab: FeedbackDialogTab;
  topicKey: string;
  topicLabel: string;
  jobId?: number;
  category: FeedbackCategory;
  explicitContext: boolean;
}

let state: FeedbackDialogSnapshot = {
  open: false,
  seq: 0,
  tab: 'submit',
  topicKey: '',
  topicLabel: '',
  jobId: undefined,
  category: 'bug',
  explicitContext: false,
};

const listeners = new Set<() => void>();

function emit(): void {
  for (const fn of listeners) fn();
}

export function openFeedbackDialog(intent?: FeedbackOpenIntent): void {
  const hasExplicit: boolean = Boolean(intent?.explicitContext || intent?.topicKey || intent?.jobId);
  state = {
    open: true,
    seq: state.seq + 1,
    tab: intent?.tab ?? 'submit',
    topicKey: intent?.topicKey?.trim() ?? '',
    topicLabel: intent?.topicLabel?.trim() ?? '',
    jobId: intent?.jobId,
    category: intent?.category ?? 'bug',
    explicitContext: hasExplicit,
  };
  emit();
}

export function setFeedbackDialogTab(tab: FeedbackDialogTab): void {
  if (!state.open || state.tab === tab) return;
  state = { ...state, tab };
  emit();
}

export function closeFeedbackDialog(): void {
  if (!state.open) return;
  state = { ...state, open: false };
  emit();
}

const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
};

const getSnapshot = (): FeedbackDialogSnapshot => state;

export function useFeedbackDialogState(): FeedbackDialogSnapshot {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
