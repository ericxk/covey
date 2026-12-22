/**
 * 业务视图共享 React Hooks 与单入口 re-export：
 * 纯函数位于 sharedLogic.ts（供 Node 单测直连），此处补充 IME 组字守卫。
 */
import * as React from 'react';

export {
  TOPIC_STATUS_DOT,
  getTopicStatusDotClass,
  isButlerTopicId,
  isTopicClosed,
  isTopicInDeskView,
  parsePositiveJobId,
} from './sharedLogic';

/** 判断键盘事件是否处于中文/日文等 IME 组字态（含 Safari keyCode === 229）。 */
export function isImeKeyEvent(
  e: React.KeyboardEvent,
  composing: boolean,
): boolean {
  return composing || e.nativeEvent.isComposing || e.keyCode === 229;
}

export interface ImeInputGuard {
  composingRef: React.RefObject<boolean>;
  onCompositionStart: () => void;
  onCompositionEnd: () => void;
  isComposing: (e: React.KeyboardEvent) => boolean;
  /** 表单内单行输入框专用：组字按 Enter 时拦截原生隐式表单提交。 */
  guardFormEnter: (e: React.KeyboardEvent) => boolean;
}

/** 统一 IME 防误提交守卫（覆盖表单单行输入、聊天发送框与问题卡输入）。 */
export function useImeGuard(): ImeInputGuard {
  const composingRef = React.useRef(false);

  const onCompositionStart = React.useCallback(() => {
    composingRef.current = true;
  }, []);

  const onCompositionEnd = React.useCallback(() => {
    composingRef.current = false;
  }, []);

  const isComposing = React.useCallback((e: React.KeyboardEvent): boolean => {
    return isImeKeyEvent(e, composingRef.current);
  }, []);

  const guardFormEnter = React.useCallback((e: React.KeyboardEvent): boolean => {
    if (e.key === 'Enter' && isImeKeyEvent(e, composingRef.current)) {
      e.preventDefault();
      return true;
    }
    return false;
  }, []);

  return React.useMemo(
    () => ({ composingRef, onCompositionStart, onCompositionEnd, isComposing, guardFormEnter }),
    [guardFormEnter, isComposing, onCompositionEnd, onCompositionStart],
  );
}
