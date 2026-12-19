/**
 * 搜更早的对话（v105+ history_search）React 钩子（Search.tsx 与 QuickSwitch.tsx 共用）：
 * - 支持显式触发（回车 / 按钮）及近期命中不足时的自动无缝衔接，放开单字词与服务端 scope='butler' 过滤；
 * - 透传 layer/status/time/after/desk 筛选与 offset 翻页追加（loadMore）；
 * - 换词、切筛选、能力关闭或卸载页面时立刻 abort 并丢弃在途请求。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  HISTORY_SEARCH_LIMIT,
  HISTORY_SEARCH_OFFSET_MOST,
  type HistorySearchGroup,
  type HistorySearchResult,
  type HistorySearchStopped,
} from '@shared/api.interface';
import { normalizeSearchFilters, type SearchFilters } from '@shared/search';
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
  filterKey: string;
  opId: string | null;
  result: HistorySearchResult | null;
  message: string;
  stopped: HistorySearchStopped | null;
  unsupported: boolean;
  loadingMore: boolean;
  loadMoreError: string | null;
  autoTriggered: boolean;
}

const IDLE_STATE: HistorySearchHookState = {
  phase: 'idle',
  query: '',
  scope: 'all',
  filterKey: '',
  opId: null,
  result: null,
  message: '',
  stopped: null,
  unsupported: false,
  loadingMore: false,
  loadMoreError: null,
  autoTriggered: false,
};

function filterSigOf(f?: SearchFilters): string {
  const n = normalizeSearchFilters(f);
  return `${n.layer}|${n.status}|${n.time}|${n.after}|${n.desk}`;
}

function appendHistoryResults(prev: HistorySearchResult | null, next: HistorySearchResult): HistorySearchResult {
  if (!prev) return next;
  const seen = new Set<string>(prev.groups.map((g: HistorySearchGroup) => g.topic_key));
  const merged: HistorySearchGroup[] = [...prev.groups];
  for (const g of next.groups) {
    if (seen.has(g.topic_key)) continue;
    seen.add(g.topic_key);
    merged.push(g);
  }
  return {
    ...next,
    groups: merged,
    total: Math.max(prev.total, next.total),
    truncated: Boolean(prev.truncated || next.truncated),
  };
}

export interface HistoryTriggerOpts {
  query?: string;
  scope?: string;
  filters?: SearchFilters;
  silentTCode?: boolean;
  silentTooShort?: boolean;
  auto?: boolean;
}

export interface UseHistorySearchReturn {
  state: HistorySearchHookState;
  busy: boolean;
  canLoadMore: boolean;
  truncated: boolean;
  phaseText: string;
  validation: HistorySearchValidation;
  /** 触发一次搜更早的对话（手动或近期命中不足自动衔接）；silentTCode / silentTooShort 为真时对应情况静默不弹提示 */
  trigger: (opts?: HistoryTriggerOpts) => void;
  /** 翻页加载下一页更早对话并追加到当前结果 */
  loadMore: () => void;
  /** 中止在途请求并回到空闲 */
  cancel: () => void;
}

export function useHistorySearch(
  query: string,
  scope: string,
  enabled: boolean,
  filters?: SearchFilters,
  v2 = true,
): UseHistorySearchReturn {
  const cleanQuery: string = query.trim();
  const cleanScope: string = scope || 'all';
  const normFilters = useMemo(() => normalizeSearchFilters(filters), [filters]);
  const fKey: string = useMemo(() => filterSigOf(normFilters), [normFilters]);
  const validation: HistorySearchValidation = useMemo(() => checkHistorySearchQuery(cleanQuery, v2), [cleanQuery, v2]);
  const queryKey: string = validation.ok ? validation.query : cleanQuery;
  const [state, setState] = useState<HistorySearchHookState>(IDLE_STATE);

  const ctrlRef = useRef<AbortController | null>(null);
  const activeReqRef = useRef<{ query: string; scope: string; filterKey: string } | null>(null);
  const seqRef = useRef<number>(0);

  const abortCurrent = useCallback((): void => {
    seqRef.current += 1;
    activeReqRef.current = null;
    if (ctrlRef.current) {
      ctrlRef.current.abort();
      ctrlRef.current = null;
    }
  }, []);

  useEffect(() => () => {
    abortCurrent();
  }, [abortCurrent]);

  // 换词、切范围/筛选或能力关闭时取消过时请求并清空过时状态
  useEffect(() => {
    const active = activeReqRef.current;
    if (!enabled || (active && (active.query !== queryKey || active.scope !== cleanScope || active.filterKey !== fKey))) {
      abortCurrent();
    }
    setState((prev: HistorySearchHookState) => {
      if (prev.phase === 'idle') return prev;
      if (enabled && prev.scope === cleanScope && prev.query === queryKey && prev.filterKey === fKey) {
        return prev;
      }
      return IDLE_STATE;
    });
  }, [queryKey, cleanScope, fKey, enabled, abortCurrent]);

  const cancel = useCallback((): void => {
    abortCurrent();
    setState(IDLE_STATE);
  }, [abortCurrent]);

  const runRequest = useCallback((
    rawQ: string,
    targetScope: string,
    targetFilters: SearchFilters,
    offset: number,
    append: boolean,
    silentTCode?: boolean,
    silentTooShort?: boolean,
    auto = false,
  ): void => {
    if (!enabled) return;
    if (append && (!v2 || offset >= HISTORY_SEARCH_OFFSET_MOST)) return;
    const v: HistorySearchValidation = checkHistorySearchQuery(rawQ, v2);
    const nextFilterKey: string = filterSigOf(targetFilters);
    const nf = normalizeSearchFilters(targetFilters);

    abortCurrent();

    // 老 Bridge（不含 history_search_v2）不支持检索管家槽位，layer='butler' 时直接跳过无效 v105 请求并给温和提示
    if (!v2 && nf.layer === 'butler') {
      if (auto || silentTCode || silentTooShort) {
        if (!append) setState(IDLE_STATE);
        return;
      }
      setState({
        phase: 'hint',
        query: rawQ,
        scope: targetScope,
        filterKey: nextFilterKey,
        opId: null,
        result: null,
        message: '当前电脑上的 Covey 版本暂不支持在“管家”层级下搜更早的对话，升级后再试',
        stopped: null,
        unsupported: true,
        loadingMore: false,
        loadMoreError: null,
        autoTriggered: auto,
      });
      return;
    }

    if (!v.ok) {
      if (
        v.reason === 'empty'
        || (v.reason === 'tcode_only' && silentTCode)
        || (v.reason === 'too_short' && silentTooShort)
      ) {
        if (!append) setState(IDLE_STATE);
        return;
      }
      setState({
        phase: 'hint',
        query: rawQ,
        scope: targetScope,
        filterKey: nextFilterKey,
        opId: null,
        result: null,
        message: v.message,
        stopped: null,
        unsupported: false,
        loadingMore: false,
        loadMoreError: null,
        autoTriggered: auto,
      });
      return;
    }

    const mySeq: number = seqRef.current;
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    activeReqRef.current = { query: v.query, scope: targetScope, filterKey: nextFilterKey };
    const projectKey: string | null = targetScope !== 'all' && targetScope !== 'butler' ? targetScope : null;
    const reqScope: 'all' | 'butler' | undefined = targetScope === 'butler' ? 'butler' : undefined;

    setState((prev: HistorySearchHookState) => ({
      phase: append && prev.result ? 'done' : 'connecting',
      query: v.query,
      scope: targetScope,
      filterKey: nextFilterKey,
      opId: null,
      result: append ? prev.result : null,
      message: '',
      stopped: null,
      unsupported: false,
      loadingMore: append,
      loadMoreError: null,
      autoTriggered: append ? prev.autoTriggered : auto,
    }));

    void runHistorySearch(
      {
        query: rawQ,
        projectKey,
        scope: reqScope,
        layer: nf.layer,
        status: nf.status,
        time: nf.time,
        after: nf.after,
        desk: nf.desk,
        offset,
        limit: HISTORY_SEARCH_LIMIT,
        v2,
        signal: ctrl.signal,
        onPhase: (phase: 'connecting' | 'searching', opId: string) => {
          if (seqRef.current !== mySeq || ctrl.signal.aborted) return;
          setState((prev: HistorySearchHookState) => (
            append ? { ...prev, opId, loadingMore: true } : { ...prev, phase, opId }
          ));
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
        setState((prev: HistorySearchHookState) => ({
          phase: 'done',
          query: v.query,
          scope: targetScope,
          filterKey: nextFilterKey,
          opId: outcome.opId,
          result: append ? appendHistoryResults(prev.result, outcome.result) : outcome.result,
          message: '',
          stopped: null,
          unsupported: false,
          loadingMore: false,
          loadMoreError: null,
          autoTriggered: append ? prev.autoTriggered : auto,
        }));
        return;
      }
      setState((prev: HistorySearchHookState) => ({
        phase: append && prev.result ? 'done' : 'failed',
        query: v.query,
        scope: targetScope,
        filterKey: nextFilterKey,
        opId: outcome.opId,
        result: append ? prev.result : null,
        message: append && prev.result ? '' : outcome.message,
        stopped: outcome.stopped,
        unsupported: outcome.unsupported,
        loadingMore: false,
        loadMoreError: append && prev.result ? (outcome.message || '加载更多更早对话没成功，稍后再试') : null,
        autoTriggered: append ? prev.autoTriggered : auto,
      }));
    }).catch(() => {
      if (seqRef.current !== mySeq || ctrl.signal.aborted) return;
      if (ctrlRef.current === ctrl) {
        ctrlRef.current = null;
        activeReqRef.current = null;
      }
      setState((prev: HistorySearchHookState) => ({
        phase: append && prev.result ? 'done' : 'failed',
        query: v.query,
        scope: targetScope,
        filterKey: nextFilterKey,
        opId: null,
        result: append ? prev.result : null,
        message: append && prev.result ? '' : '搜更早的对话没成功，稍后再试',
        stopped: null,
        unsupported: false,
        loadingMore: false,
        loadMoreError: append && prev.result ? '加载更多更早对话没成功，稍后再试' : null,
        autoTriggered: append ? prev.autoTriggered : auto,
      }));
    });
  }, [enabled, v2, abortCurrent]);

  const trigger = useCallback((opts?: HistoryTriggerOpts): void => {
    const rawQ: string = (opts?.query ?? cleanQuery).trim();
    const targetScope: string = opts?.scope ?? cleanScope;
    const targetFilters: SearchFilters = opts?.filters ?? normFilters;
    runRequest(rawQ, targetScope, targetFilters, 0, false, opts?.silentTCode, opts?.silentTooShort, Boolean(opts?.auto));
  }, [cleanQuery, cleanScope, normFilters, runRequest]);

  const loadMore = useCallback((): void => {
    if (!v2 || !state.result || !state.result.more || state.loadingMore) return;
    const nextOffset: number = state.result.groups.length;
    if (nextOffset >= HISTORY_SEARCH_OFFSET_MOST) return;
    runRequest(cleanQuery, cleanScope, normFilters, nextOffset, true, true, true, state.autoTriggered);
  }, [v2, state.result, state.loadingMore, state.autoTriggered, cleanQuery, cleanScope, normFilters, runRequest]);

  // 刚换词/切筛选、effect 尚未提交的这一帧，不露出上一词的旧结果
  const freshState: HistorySearchHookState =
    enabled && state.phase !== 'idle' && state.scope === cleanScope && state.query === queryKey && state.filterKey === fKey
      ? state
      : IDLE_STATE;

  const busy: boolean = freshState.phase === 'connecting' || freshState.phase === 'searching';
  const canLoadMore: boolean = Boolean(
    v2 && freshState.result?.more && freshState.result.groups.length < HISTORY_SEARCH_OFFSET_MOST,
  );
  const truncated: boolean = Boolean(freshState.result?.truncated);
  return {
    state: freshState,
    busy,
    canLoadMore,
    truncated,
    phaseText: historyPhaseWords(freshState.phase),
    validation,
    trigger,
    loadMore,
    cancel,
  };
}
