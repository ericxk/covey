/**
 * 业务视图共享 React Hooks 与单入口 re-export：
 * 纯函数位于 sharedLogic.ts（供 Node 单测直连），此处补充 IME 组字守卫与统一托管切换 Hook。
 */
import * as React from 'react';
import { toast } from 'sonner';
import { useWorkspace } from './WorkspaceContext';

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

/** 统一 IME 防误提交守卫（覆盖表单单行输入、聊天发送框与行内编辑器）。 */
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

/** 统一话题托管权切换（带并发禁用锁、错误提示与可撤销 toast，全站共用同一文案口径）。 */
export function useTopicCustodyToggle(): {
  busyTopicId: string | null;
  toggleCustody: (
    topicId: string,
    currentCustody: 'owner' | 'lead',
    targetCustody?: 'owner' | 'lead',
  ) => Promise<void>;
} {
  const { engine } = useWorkspace();
  const [busyTopicId, setBusyTopicId] = React.useState<string | null>(null);

  const toggleCustody = React.useCallback(
    async (
      topicId: string,
      currentCustody: 'owner' | 'lead',
      targetCustody?: 'owner' | 'lead',
    ): Promise<void> => {
      if (busyTopicId === topicId) return;
      const next: 'owner' | 'lead' = targetCustody ?? (currentCustody === 'lead' ? 'owner' : 'lead');
      setBusyTopicId(topicId);
      try {
        await engine.setTopicCustody(topicId, next);
        toast.success(next === 'owner' ? '已切到我在手，负责人暂不干涉' : '已交回负责人后台托管', {
          action: {
            label: '撤销',
            onClick: () => {
              void engine.setTopicCustody(topicId, currentCustody).catch((undoErr) => {
                toast.error(undoErr instanceof Error ? undoErr.message : '撤销托管切换失败');
              });
            },
          },
        });
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '切换托管状态失败');
      } finally {
        setBusyTopicId((cur) => (cur === topicId ? null : cur));
      }
    },
    [busyTopicId, engine],
  );

  return { busyTopicId, toggleCustody };
}
