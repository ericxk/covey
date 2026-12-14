/**
 * 搜更早的对话（v105 history_search）React 钩子（Search.tsx 与 QuickSwitch.tsx 共用）：
 * - 只在显式调用 trigger（回车或点击按钮）时发请求，打字过程中绝不自动发；
 * - 换词、切范围、能力关闭或卸载页面时立刻 abort 并丢弃在途请求；
 * - 以服务端返回的 op_id 为准，出现 picked_at 后自动切到“正在搜更早的对话…”。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { HISTORY_SEARCH_LIMIT_MOST, type HistorySearchResult, type HistorySearchStopped } from '@shared/api.interface';
import { fetchOutboxStatus, postOutbox } from '@client/src/api/workbench';
import { newOpId } from './query-shared';
import {
  checkHistorySearchQuery,
  historyPhaseWords,
  runHistorySearch,
  type HistorySearchPhase,
  type HistorySearchValidation,
} from '@client/src/cv/historySearch';

export interface HistorySearchHookState {
  phase: HistorySearchPhase;
  query: string;
  scope: string;
  opId: string | null;
  result: HistorySearchResult | null;
  message: string;
  stopped: HistorySearchStopped | null;
  unsupported: boolean;
}

const IDLE_STATE: HistorySearchHookState = {
  phase: 'idle',
  query: '',
  scope: 'all',
  opId: null,
  result: null,
  message: '',
  stopped: null,
  unsupported: false,
};

export interface UseHistorySearchReturn {
  state: HistorySearchHookState;
  busy: boolean;
  phaseText: string;
  validation: HistorySearchValidation;
  /** 显式触发一次搜更早的对话（回车或点按钮）；silentTCode / silentTooShort 为真时对应情况静默不弹提示 */
  trigger: (opts?: { query?: string; scope?: string; silentTCode?: boolean; silentTooShort?: boolean }) => void;
  /** 中止在途请求并回到空闲 */
  cancel: () => void;
}

export function useHistorySearch(query: string, scope: string, enabled: boolean): UseHistorySearchReturn {
  const cleanQuery: string = query.trim();
  const cleanScope: string = scope || 'all';
  const validation: HistorySearchValidation = useMemo(() => checkHistorySearchQuery(cleanQuery), [cleanQuery]);
  const queryKey: string = validation.ok ? validation.query : cleanQuery;
  const [state, setState] = useState<HistorySearchHookState>(IDLE_STATE);

  const ctrlRef = useRef<AbortController | null>(null);
  const activeReqRef = useRef<{ query: string; scope: string } | null>(null);
  const seqRef = useRef<number>(0);

  const abortCurrent = useCallback((): void => {
    seqRef.current += 1;
    activeReqRef.current = null;
    if (ctrlRef.current) {
      ctrlRef.current.abort();
      ctrlRef.current = null;
    }
  }, []);

  // 卸载页面或关闭弹窗时立刻取消在途请求
  useEffect(() => () => {
    abortCurrent();
  }, [abortCurrent]);

  // 换词、切范围或能力关闭时取消过时请求并清空过时状态；
  // 若 trigger 在同一帧先改了 URL 再发起新词搜索，activeReqRef 与新 queryKey 一致，不误杀刚发出的请求
  useEffect(() => {
    const active = activeReqRef.current;
    if (!enabled || (active && (active.query !== queryKey || active.scope !== cleanScope))) {
      abortCurrent();
    }
    setState((prev: HistorySearchHookState) => {
      if (prev.phase === 'idle') return prev;
      if (enabled && prev.scope === cleanScope && prev.query === queryKey) {
        return prev;
      }
      return IDLE_STATE;
    });
  }, [queryKey, cleanScope, enabled, abortCurrent]);

  const cancel = useCallback((): void => {
    abortCurrent();
    setState(IDLE_STATE);
  }, [abortCurrent]);

  const trigger = useCallback((opts?: { query?: string; scope?: string; silentTCode?: boolean; silentTooShort?: boolean }): void => {
    if (!enabled) return;
    const rawQ: string = (opts?.query ?? cleanQuery).trim();
    const targetScope: string = opts?.scope ?? cleanScope;
    const v: HistorySearchValidation = checkHistorySearchQuery(rawQ);

    abortCurrent();

    if (!v.ok) {
      if (
        v.reason === 'empty'
        || (v.reason === 'tcode_only' && opts?.silentTCode)
        || (v.reason === 'too_short' && opts?.silentTooShort)
      ) {
        setState(IDLE_STATE);
        return;
      }
      setState({
        phase: 'hint',
        query: rawQ,
        scope: targetScope,
        opId: null,
        result: null,
        message: v.message,
        stopped: null,
        unsupported: false,
      });
      return;
    }

    const mySeq: number = seqRef.current;
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    activeReqRef.current = { query: v.query, scope: targetScope };
    const projectKey: string | null = targetScope !== 'all' && targetScope !== 'butler' ? targetScope : null;
    // 协议暂不支持服务端按管家私聊筛，拉满上限 50 降低被群聊与专项话题挤空的概率
    const limit: number | undefined = targetScope === 'butler' ? HISTORY_SEARCH_LIMIT_MOST : undefined;

    setState({
      phase: 'connecting',
      query: v.query,
      scope: targetScope,
      opId: null,
      result: null,
      message: '',
      stopped: null,
      unsupported: false,
    });

    void runHistorySearch(
      {
        query: rawQ,
        projectKey,
        limit,
        signal: ctrl.signal,
        onPhase: (phase: 'connecting' | 'searching', opId: string) => {
          if (seqRef.current !== mySeq || ctrl.signal.aborted) return;
          setState((prev: HistorySearchHookState) => ({ ...prev, phase, opId }));
        },
      },
      {
        post: postOutbox,
        poll: fetchOutboxStatus,
        newOpId,
      },
    ).then((outcome) => {
      if (seqRef.current !== mySeq || ctrl.signal.aborted || outcome.kind === 'aborted') return;
      if (ctrlRef.current === ctrl) {
        ctrlRef.current = null;
        activeReqRef.current = null;
      }
      if (outcome.kind === 'done') {
        setState({
          phase: 'done',
          query: v.query,
          scope: targetScope,
          opId: outcome.opId,
          result: outcome.result,
          message: '',
          stopped: null,
          unsupported: false,
        });
        return;
      }
      setState({
        phase: 'failed',
        query: v.query,
        scope: targetScope,
        opId: outcome.opId,
        result: null,
        message: outcome.message,
        stopped: outcome.stopped,
        unsupported: outcome.unsupported,
      });
    }).catch(() => {
      if (seqRef.current !== mySeq || ctrl.signal.aborted) return;
      if (ctrlRef.current === ctrl) {
        ctrlRef.current = null;
        activeReqRef.current = null;
      }
      setState({
        phase: 'failed',
        query: v.query,
        scope: targetScope,
        opId: null,
        result: null,
        message: '搜更早的对话没成功，稍后再试',
        stopped: null,
        unsupported: false,
      });
    });
  }, [enabled, cleanQuery, cleanScope, abortCurrent]);

  // 刚换词/切范围、effect 尚未提交的这一帧，不露出上一词的旧结果
  const freshState: HistorySearchHookState =
    enabled && state.phase !== 'idle' && state.scope === cleanScope && state.query === queryKey
      ? state
      : IDLE_STATE;

  const busy: boolean = freshState.phase === 'connecting' || freshState.phase === 'searching';
  return {
    state: freshState,
    busy,
    phaseText: historyPhaseWords(freshState.phase),
    validation,
    trigger,
    cancel,
  };
}
