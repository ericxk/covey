import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Bot, ChevronDown, ChevronRight, Circle, FileText, Globe, Lightbulb, Pencil, Search, Terminal } from 'lucide-react';
import type { StepView, StepsFetchResult, TurnProgressNote } from '@shared/api.interface';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { STEP_CLS } from './lib';
import { fmtDur, shortWhen } from './format';
import { Md } from './Md';
import { plainReceipt } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import { Dot, useTick } from './ui';
import { canDo } from './webOps';
import {
  CHAPTERS_PAGE_SIZE,
  CHAPTER_STEP_PAGE,
  PILL_SLOW_TAG_SEC,
  SLOW_STEP_SEC,
  STEPS_PAGE_SIZE,
  buildProcessModel,
  filterChaptersSlow,
  fmtStepDur,
  mergeFullProcess,
  sliceChapterSteps,
  sliceChapters,
  slicePlainSteps,
  stepParts,
  type ProcessChapter,
  type ProcessStepItem,
} from './processStream';

export { stepParts } from './processStream';

const STEPS_FETCH_WAIT_MS = 12000;
const FULL_STEPS_CACHE_MAX = 16;
const fullStepsCache = new Map<string, StepsFetchResult>();

function readCachedSteps(key: string): StepsFetchResult | null {
  if (!key) return null;
  const hit: StepsFetchResult | undefined = fullStepsCache.get(key);
  if (!hit) return null;
  fullStepsCache.delete(key);
  fullStepsCache.set(key, hit);
  return hit;
}

function writeCachedSteps(key: string, data: StepsFetchResult): void {
  if (!key) return;
  fullStepsCache.delete(key);
  fullStepsCache.set(key, data);
  while (fullStepsCache.size > FULL_STEPS_CACHE_MAX) {
    const oldest: string | undefined = fullStepsCache.keys().next().value;
    if (oldest !== undefined) fullStepsCache.delete(oldest);
    else break;
  }
}

type FetchState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'loaded'; complete: boolean }
  | { status: 'unsupported' }
  | { status: 'fallback'; note: string; retryable: boolean };

const ICON: Record<string, React.ReactNode> = {
  read: <FileText />,
  edit: <Pencil />,
  command: <Terminal />,
  search: <Search />,
  subagent: <Bot />,
  think: <Lightbulb />,
  web: <Globe />,
  other: <Circle />,
};

const clockSec = (sec: number | null): string =>
  sec ? new Date(sec * 1000).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '';

const barToneClass = (item: ProcessStepItem): string => {
  if (item.failed) return ' fail';
  if (item.slow) return ' slow';
  const cls: string = STEP_CLS[item.step.kind] ?? '';
  return cls ? ` ${cls}` : '';
};

const StepRow = React.memo(function StepRow({
  item,
  totalSteps,
  maxDur,
  expanded,
  onToggle,
}: {
  item: ProcessStepItem;
  totalSteps: number;
  maxDur: number;
  expanded: boolean;
  onToggle: (key: string) => void;
}) {
  const { step, parts, dur, running, slow, failed } = item;
  const pct: number = Math.max(4, Math.min(100, (dur / Math.max(maxDur, 1)) * 100));
  const durLabel: string = running ? `已跑 ${Math.max(1, Math.round(dur))} 秒` : failed ? '出错' : fmtStepDur(dur);
  const fullName: string = parts.name.startsWith('…/') && parts.more ? parts.more : parts.name;
  const extraCmd: string = parts.more && !(parts.name.startsWith('…/') && parts.more) ? parts.more : '';
  return (
    <div className="ps-sitem" data-step-index={item.index}>
      <button
        type="button"
        className={`ps-srow${running ? ' is-live' : ''}${failed ? ' fail' : ''}${expanded ? ' on' : ''}`}
        aria-expanded={expanded}
        onClick={() => onToggle(item.key)}
      >
        <span className="ps-sico" aria-hidden="true">
          {running ? <Dot tone="running" /> : (ICON[step.kind] ?? ICON.other)}
        </span>
        <span className="ps-sname">
          {parts.name}
          {parts.tag ? <span className="ps-stag">{parts.tag}</span> : null}
        </span>
        <span className="ps-sbar" aria-hidden="true">
          <i className={`ps-sbar-fill${barToneClass(item)}${running ? ' is-live' : ''}`} style={{ width: `${pct.toFixed(1)}%` }} />
        </span>
        <span className={`ps-sdur${slow ? ' slow' : ''}${failed ? ' fail' : ''}`}>{durLabel}</span>
      </button>
      {expanded ? (
        <div className="ps-sdet">
          {fullName !== parts.name ? <div className="ps-sdet-n">{fullName}</div> : null}
          {extraCmd ? <code className="ps-sdet-c">{extraCmd}</code> : null}
          <div className="ps-sdet-m">
            {totalSteps > 1 ? (
              <>
                第 {item.index} / {totalSteps} 步
                <span className="sep">｜</span>
              </>
            ) : null}
            {step.started_at ? `${clockSec(step.started_at)} → ${running ? '现在' : clockSec(step.ended_at)}` : '时刻未知'}
            <span className="sep">｜</span>
            {running ? `已运行 ${fmtStepDur(dur)}` : `耗时 ${fmtStepDur(dur)}`}
            {parts.verb ? (
              <>
                <span className="sep">｜</span>
                {parts.verb}
              </>
            ) : null}
            {failed ? (
              <>
                <span className="sep">｜</span>
                <span className="ps-sdet-f">出错</span>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
});

export interface ProcessStreamProps {
  topicKey?: string;
  jobId?: string | null;
  steps?: StepView[];
  totalSteps?: number;
  progressNotes?: TurnProgressNote[];
  liveBody?: string;
  live: boolean;
  brief?: boolean;
  startedAt?: number | null;
  elapsed?: number | null;
  liveHeadline?: string;
  liveWaitSub?: string;
  stuck?: boolean;
  /** 是否允许顶栏整体折叠成一行（运行态启用；已完成轮次由外层按钮控制显隐时设为 false） */
  collapsible?: boolean;
  footer?: React.ReactNode;
}

/**
 * 方案 1「叙事主线交织流」（对标 Claude Extended Thinking + Perplexity Steps）：
 * - 整块对齐 740px 对话阅读列宽，彻底淘汰空旷横向甘特与 280px 固定高度嵌套滚框；
 * - 中文进展为主时间线章节，每段触发的工具收成轻胶囊挂在对应章节下方，点击原地展开全宽步骤行与 64px 耗时微条；
 * - 常规同步保持最近 80 步轻量；点「全部工具」或「加载全部 N 步」时经 steps_fetch（v70）按需补齐完整步骤与进展，并分段展开保流畅。
 */
export const ProcessStream: React.FC<ProcessStreamProps> = ({
  topicKey,
  jobId,
  steps,
  totalSteps,
  progressNotes,
  liveBody,
  live,
  brief,
  startedAt,
  elapsed,
  liveHeadline,
  liveWaitSub,
  stuck,
  collapsible = false,
  footer,
}) => {
  const qc = useQueryClient();
  const ops = useWebOps();
  const now: number = useTick(live ? 1000 : 3600000);
  const cacheKey: string = topicKey && jobId ? `${topicKey}:${jobId}` : '';

  const [fetched, setFetched] = useState<StepsFetchResult | null>(() => readCachedSteps(cacheKey));
  const [fetchState, setFetchState] = useState<FetchState>(() => {
    const cached: StepsFetchResult | null = readCachedSteps(cacheKey);
    return cached ? { status: 'loaded', complete: cached.complete !== false } : { status: 'idle' };
  });
  const goneRef = useRef<boolean>(false);
  const fetchingRef = useRef<boolean>(false);

  useEffect(() => {
    goneRef.current = false;
    return () => {
      goneRef.current = true;
    };
  }, []);

  useEffect(() => {
    const cached: StepsFetchResult | null = readCachedSteps(cacheKey);
    setFetched(cached);
    setFetchState(cached ? { status: 'loaded', complete: cached.complete !== false } : { status: 'idle' });
    fetchingRef.current = false;
  }, [cacheKey]);

  const merged = useMemo(
    () => mergeFullProcess(fetched, steps, totalSteps, progressNotes),
    [fetched, steps, totalSteps, progressNotes],
  );

  const model = useMemo(
    () =>
      buildProcessModel({
        steps: merged.steps,
        totalSteps: merged.totalSteps,
        progressNotes: merged.progressNotes,
        liveBody,
        live,
        startedAt,
        elapsed,
        now,
      }),
    [merged.steps, merged.totalSteps, merged.progressNotes, liveBody, live, startedAt, elapsed, now],
  );

  const hasNarrative: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => !!c.text);
  const [cardOpen, setCardOpen] = useState<boolean>(() => !collapsible || hasNarrative);
  const [userToggledCard, setUserToggledCard] = useState<boolean>(false);
  const [earlierOpen, setEarlierOpen] = useState<boolean>(false);
  const [chapterLimit, setChapterLimit] = useState<number>(CHAPTERS_PAGE_SIZE);
  const [plainLimit, setPlainLimit] = useState<number>(STEPS_PAGE_SIZE);
  const [chStepLimits, setChStepLimits] = useState<Record<string, number>>({});
  const [slowOnly, setSlowOnly] = useState<boolean>(false);
  const [allToolsOpen, setAllToolsOpen] = useState<boolean>(false);
  const [chOpenMap, setChOpenMap] = useState<Record<string, boolean>>({});
  const [openStepKey, setOpenStepKey] = useState<string>('');

  // 运行中刚出现第一条中文进展时，如用户未手动收起，自动平滑露出最新叙事流
  useEffect(() => {
    if (collapsible && live && hasNarrative && !userToggledCard) {
      setCardOpen(true);
    }
  }, [collapsible, live, hasNarrative, userToggledCard]);

  // 慢步骤归零时自动关闭慢步骤筛选
  useEffect(() => {
    if (slowOnly && model.slowCount === 0) setSlowOnly(false);
  }, [slowOnly, model.slowCount]);

  const opsKnown: boolean = ops !== undefined;
  const supportsFetch: boolean = canDo(ops, 'steps_fetch');
  const canRequestFetch: boolean = !!cacheKey && (!opsKnown || supportsFetch);

  const triggerFetchFull = useCallback(async (): Promise<void> => {
    if (!topicKey || !jobId || fetchingRef.current) return;
    if (ops !== undefined && !canDo(ops, 'steps_fetch')) {
      setFetchState({ status: 'unsupported' });
      return;
    }
    fetchingRef.current = true;
    setFetchState({ status: 'loading' });
    const r: OpResult = await sendOp(
      { op_id: newOpId(), kind: 'steps_fetch', topic_key: topicKey, payload: { job_id: jobId } },
      qc,
      undefined,
      () => goneRef.current,
      STEPS_FETCH_WAIT_MS,
    );
    fetchingRef.current = false;
    if (goneRef.current) return;
    if (r.phase === 'done' && r.data && (r.data.steps.length > 0 || (r.data.progress_notes?.length ?? 0) > 0)) {
      writeCachedSteps(cacheKey, r.data);
      setFetched(r.data);
      setFetchState({ status: 'loaded', complete: r.data.complete !== false });
      setEarlierOpen(true);
      setChapterLimit((n: number) => Math.max(n, CHAPTERS_PAGE_SIZE));
      setPlainLimit((n: number) => Math.max(n, STEPS_PAGE_SIZE));
      return;
    }
    if (r.phase === 'done') {
      setFetchState({
        status: 'fallback',
        note: '当前网页服务版本暂未返回更早步骤，继续展示已同步步骤',
        retryable: false,
      });
      return;
    }
    if (r.phase === 'timeout') {
      setFetchState({
        status: 'fallback',
        note: 'Covey 暂时离线或响应较慢，继续展示最近步骤',
        retryable: true,
      });
      return;
    }
    if (r.phase === 'unsent') {
      setFetchState({
        status: 'fallback',
        note: '暂时连不上网页服务，继续展示最近步骤',
        retryable: true,
      });
      return;
    }
    const reason: string = plainReceipt(r.message);
    setFetchState({
      status: 'fallback',
      note: reason || '暂时无法加载更早步骤，继续展示最近步骤',
      retryable: !/已清理|不认识|没有可展示|只有机器人的使用者/u.test(reason),
    });
  }, [topicKey, jobId, cacheKey, ops, qc]);

  const filteredChapters: ProcessChapter[] = useMemo(
    () => filterChaptersSlow(model.chapters, slowOnly),
    [model.chapters, slowOnly],
  );
  const chapterSlice = useMemo(
    () =>
      sliceChapters(filteredChapters, {
        live,
        brief,
        expandedEarlier: earlierOpen,
        slowOnly,
        maxShown: earlierOpen ? chapterLimit : undefined,
      }),
    [filteredChapters, live, brief, earlierOpen, slowOnly, chapterLimit],
  );

  const plainFilteredSteps: ProcessStepItem[] = useMemo(
    () => (slowOnly ? model.steps.filter((s: ProcessStepItem) => s.slow || s.running) : model.steps),
    [model.steps, slowOnly],
  );
  const plainSlice = useMemo(
    () =>
      slicePlainSteps(plainFilteredSteps, {
        expandedEarlier: earlierOpen,
        slowOnly,
        maxShown: earlierOpen ? plainLimit : undefined,
      }),
    [plainFilteredSteps, earlierOpen, slowOnly, plainLimit],
  );

  const hasCollapsibleToolGroups: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => c.steps.length > 0);
  const showAllToolsAction: boolean = hasCollapsibleToolGroups || model.truncated;
  const totalSecLabel: string = model.totalSec > 0 ? fmtDur(model.totalSec) : '';
  const splitLabel: string = !live && model.shownSteps > 0
    ? (model.thinkSec !== null
      ? `工具 ${fmtDur(model.toolSec)} · 思考 ${fmtDur(model.thinkSec)}`
      : `工具 ${fmtDur(model.toolSec)}`)
    : '';
  const toggleCard = (): void => {
    if (!collapsible) return;
    setUserToggledCard(true);
    setCardOpen((v: boolean) => !v);
  };
  const toggleChapterTools = (id: string, currentlyOpen: boolean): void => {
    setChOpenMap((prev: Record<string, boolean>) => ({ ...prev, [id]: !currentlyOpen }));
  };
  const toggleStep = useCallback((key: string): void => {
    setOpenStepKey((cur: string) => (cur === key ? '' : key));
  }, []);

  const handleAllToolsClick = (): void => {
    const next: boolean = !allToolsOpen;
    setAllToolsOpen(next);
    setChOpenMap({});
    if (next) {
      if (model.mode === 'steps-only') {
        setEarlierOpen(true);
        setPlainLimit((n: number) => Math.max(n, STEPS_PAGE_SIZE));
      }
      const alreadyCapped: boolean = fetchState.status === 'loaded' && !fetchState.complete;
      if (model.truncated && cacheKey && fetchState.status !== 'loading' && !alreadyCapped) {
        if (opsKnown && !supportsFetch) {
          setFetchState({ status: 'unsupported' });
        } else {
          void triggerFetchFull();
        }
      }
    } else if (model.mode === 'steps-only') {
      setEarlierOpen(false);
    }
  };

  const canLoadOlderTrace: boolean = !live && model.shownSteps === 0 && !!cacheKey;
  const canExpandBody: boolean = model.chapters.length > 0 || model.steps.length > 0 || canLoadOlderTrace || !!footer;
  const defaultChapterKeep: number = live ? (brief ? 1 : 2) : 8;

  return (
    <div
      className={`ps-card${live ? ' is-live' : ''}${stuck ? ' stuck' : ''}${!cardOpen ? ' folded' : ''}`}
      data-testid={live ? 'live-process-card' : 'process-stream-card'}
    >
      <div className="ps-head">
        {collapsible && canExpandBody ? (
          <button
            type="button"
            className="ps-head-main"
            onClick={toggleCard}
            aria-expanded={cardOpen}
            title={cardOpen ? '收起过程' : '展开过程'}
          >
            <Dot tone={live ? (stuck ? 'stuck' : 'running') : 'done'} />
            {model.totalSteps > 0 ? <b>{model.totalSteps} 步</b> : <b>过程</b>}
            {totalSecLabel ? <span className="ps-dur">{totalSecLabel}</span> : null}
            {!cardOpen && liveHeadline ? <span className="ps-now">{liveHeadline}</span> : null}
            {liveWaitSub ? <span className={`ps-wait${stuck ? ' stuck' : ''}`}>{liveWaitSub}</span> : null}
            {!live && splitLabel ? <span className="ps-split">{splitLabel}</span> : null}
          </button>
        ) : (
          <div className="ps-head-main static">
            <Dot tone={live ? (stuck ? 'stuck' : 'running') : 'done'} />
            {model.totalSteps > 0 ? <b>{model.totalSteps} 步</b> : <b>过程</b>}
            {totalSecLabel ? <span className="ps-dur">{totalSecLabel}</span> : null}
            {live && liveHeadline && !hasNarrative ? <span className="ps-now">{liveHeadline}</span> : null}
            {liveWaitSub ? <span className={`ps-wait${stuck ? ' stuck' : ''}`}>{liveWaitSub}</span> : null}
            {!live && splitLabel ? <span className="ps-split">{splitLabel}</span> : null}
          </div>
        )}
        {cardOpen && (model.slowCount > 0 || showAllToolsAction) ? (
          <div className="ps-actions">
            {model.slowCount > 0 ? (
              <button
                type="button"
                className={`ps-chip${slowOnly ? ' active' : ''}`}
                aria-pressed={slowOnly}
                data-testid="process-slow-filter"
                onClick={() => setSlowOnly((v: boolean) => !v)}
              >
                仅慢步骤（&gt;{SLOW_STEP_SEC} 秒）
              </button>
            ) : null}
            {showAllToolsAction ? (
              <button
                type="button"
                className={`ps-chip${allToolsOpen ? ' active' : ''}`}
                aria-pressed={allToolsOpen}
                aria-busy={fetchState.status === 'loading'}
                data-testid="process-all-tools-toggle"
                onClick={handleAllToolsClick}
              >
                {fetchState.status === 'loading' ? '加载中…' : allToolsOpen ? '收起工具' : '全部工具'}
              </button>
            ) : null}
          </div>
        ) : null}
        {collapsible && canExpandBody ? (
          <button
            type="button"
            className="ps-chev"
            onClick={toggleCard}
            aria-label={cardOpen ? '收起过程' : '展开过程'}
            aria-expanded={cardOpen}
          >
            {cardOpen ? <ChevronDown /> : <ChevronRight />}
          </button>
        ) : null}
      </div>

      {cardOpen && canExpandBody ? (
        <div className="ps-body" data-testid={live ? 'live-progress-notes' : 'process-stream-body'}>
          {model.truncated ? (
            <div className="wf-trunc" data-testid="steps-truncated-note" role="status">
              <span className="wf-trunc-main">
                {fetchState.status === 'loading' ? (
                  <>
                    <Dot tone="running" />
                    <span data-testid="steps-fetch-loading">正在加载全部 {model.totalSteps} 步…</span>
                  </>
                ) : fetchState.status === 'loaded' && !fetchState.complete ? (
                  <span>已加载最近 {model.shownSteps} 步（共 {model.totalSteps} 步，已达单次拉取上限）</span>
                ) : fetchState.status === 'unsupported' || (opsKnown && !supportsFetch && !!cacheKey) ? (
                  <span data-testid="steps-fetch-note">
                    仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）· 当前 Covey 版本暂不支持加载更早步骤
                  </span>
                ) : fetchState.status === 'fallback' ? (
                  <span data-testid="steps-fetch-note">
                    仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）· {fetchState.note}
                  </span>
                ) : (
                  <span>仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）</span>
                )}
              </span>
              {fetchState.status === 'loading' ? null : fetchState.status === 'fallback' && fetchState.retryable ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => void triggerFetchFull()}
                >
                  重试
                </button>
              ) : fetchState.status === 'idle' && canRequestFetch ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => {
                    setAllToolsOpen(true);
                    void triggerFetchFull();
                  }}
                >
                  加载全部 {model.totalSteps} 步
                </button>
              ) : fetchState.status === 'loaded' && fetchState.complete && canRequestFetch ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => void triggerFetchFull()}
                >
                  补齐最新 {model.totalSteps} 步
                </button>
              ) : null}
            </div>
          ) : canLoadOlderTrace ? (
            <div className="wf-trunc" data-testid="older-steps-fetch-bar" role="status">
              <span className="wf-trunc-main">
                {fetchState.status === 'loading' ? (
                  <>
                    <Dot tone="running" />
                    <span data-testid="steps-fetch-loading">正在从本机加载本轮执行步骤…</span>
                  </>
                ) : fetchState.status === 'unsupported' || (opsKnown && !supportsFetch) ? (
                  <span data-testid="steps-fetch-note">本轮较早，当前 Covey 版本暂不支持按需加载历史步骤</span>
                ) : fetchState.status === 'fallback' ? (
                  <span data-testid="steps-fetch-note">本轮较早，{fetchState.note}</span>
                ) : (
                  <span>本轮较早，常规同步未保留执行步骤</span>
                )}
              </span>
              {fetchState.status === 'loading' ? null : fetchState.status === 'fallback' && fetchState.retryable ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => void triggerFetchFull()}
                >
                  重试
                </button>
              ) : fetchState.status === 'idle' && canRequestFetch ? (
                <button
                  type="button"
                  className="ps-trunc-btn"
                  data-testid="load-full-steps-btn"
                  onClick={() => {
                    setAllToolsOpen(true);
                    void triggerFetchFull();
                  }}
                >
                  加载本轮步骤
                </button>
              ) : null}
            </div>
          ) : null}

          {model.mode === 'narrative' ? (
            <div className="ps-stream">
              {chapterSlice.earlierCount > 0 ? (
                <div className="ps-fold-row">
                  <button
                    type="button"
                    className="ps-fold-btn"
                    aria-expanded={earlierOpen}
                    data-testid="live-progress-toggle"
                    onClick={() => {
                      if (!earlierOpen) {
                        setEarlierOpen(true);
                        setChapterLimit(Math.max(CHAPTERS_PAGE_SIZE, chapterSlice.shown.length + CHAPTERS_PAGE_SIZE));
                      } else {
                        setChapterLimit((n: number) => n + CHAPTERS_PAGE_SIZE);
                      }
                    }}
                  >
                    <ChevronRight />
                    {chapterSlice.earlierCount > CHAPTERS_PAGE_SIZE
                      ? `${earlierOpen ? '再展开' : '展开'}较早 ${CHAPTERS_PAGE_SIZE} 段进展（还剩 ${chapterSlice.earlierCount} 段 · ${chapterSlice.earlierSteps} 步）`
                      : `展开较早 ${chapterSlice.earlierCount} 段进展${chapterSlice.earlierSteps > 0 ? `（含 ${chapterSlice.earlierSteps} 个步骤）` : ''}`}
                  </button>
                  {chapterSlice.earlierCount > CHAPTERS_PAGE_SIZE ? (
                    <button
                      type="button"
                      className="ps-more-btn"
                      data-testid="expand-all-chapters-btn"
                      onClick={() => {
                        setEarlierOpen(true);
                        setChapterLimit(filteredChapters.length);
                      }}
                    >
                      一次展开全部
                    </button>
                  ) : null}
                </div>
              ) : earlierOpen && !slowOnly && filteredChapters.length > defaultChapterKeep ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => {
                    setEarlierOpen(false);
                    setChapterLimit(CHAPTERS_PAGE_SIZE);
                  }}
                >
                  <ChevronDown />
                  收起较早进展
                </button>
              ) : null}

              {chapterSlice.shown.length ? (
                chapterSlice.shown.map((ch: ProcessChapter, idx: number) => {
                  const isLast: boolean = idx === chapterSlice.shown.length - 1;
                  const isLiveChapter: boolean = live && (ch.hasRunning || isLast);
                  const manualState: boolean | undefined = chOpenMap[ch.id];
                  const defaultExpanded: boolean = allToolsOpen || slowOnly || (live && ch.hasRunning);
                  const toolsExpanded: boolean = manualState !== undefined ? manualState : defaultExpanded;
                  const firstKind: string = ch.steps[0]?.step.kind ?? 'command';
                  const timeStr: string = shortWhen(ch.at);
                  const visibleLimit: number = chStepLimits[ch.id] ?? CHAPTER_STEP_PAGE;
                  const chSteps = slowOnly ? { shown: ch.steps, hidden: 0 } : sliceChapterSteps(ch.steps, visibleLimit);
                  return (
                    <div
                      key={ch.id}
                      className={`ps-ch${isLiveChapter ? ' live-ch' : isLast ? ' latest' : ''}`}
                    >
                      <span className="ps-rail" aria-hidden="true">
                        {live && ch.hasRunning ? <Dot tone="running" /> : <i className="ps-dot" />}
                        {!isLast ? <span className="ps-line" /> : null}
                      </span>
                      <div className="ps-ch-body">
                        {ch.text ? (
                          <div className="ps-ch-content">
                            {timeStr ? <span className="ps-clock">{timeStr}</span> : null}
                            <div className="ps-ch-md">
                              <Md body={ch.text} dim={false} />
                            </div>
                          </div>
                        ) : null}
                        {ch.steps.length ? (
                          toolsExpanded ? (
                            <div className="ps-tbox" data-testid="process-tool-box">
                              <button
                                type="button"
                                className="ps-tbox-hd"
                                aria-expanded={true}
                                onClick={() => toggleChapterTools(ch.id, true)}
                              >
                                <ChevronDown />
                                <span>
                                  {ch.lead ? '先执行' : '本段执行'} {ch.steps.length} 个工具 · 合计 {fmtStepDur(ch.toolSec)}
                                </span>
                              </button>
                              {chSteps.hidden > 0 ? (
                                <div className="ps-ch-more">
                                  <button
                                    type="button"
                                    className="ps-more-btn"
                                    data-testid="chapter-more-steps-btn"
                                    onClick={() =>
                                      setChStepLimits((prev: Record<string, number>) => ({
                                        ...prev,
                                        [ch.id]: (prev[ch.id] ?? CHAPTER_STEP_PAGE) + STEPS_PAGE_SIZE,
                                      }))
                                    }
                                  >
                                    再展开较早 {Math.min(STEPS_PAGE_SIZE, chSteps.hidden)} 步（本段还剩 {chSteps.hidden} 步）
                                  </button>
                                  <button
                                    type="button"
                                    className="ps-more-btn"
                                    data-testid="chapter-all-steps-btn"
                                    onClick={() =>
                                      setChStepLimits((prev: Record<string, number>) => ({
                                        ...prev,
                                        [ch.id]: ch.steps.length,
                                      }))
                                    }
                                  >
                                    本段全展开
                                  </button>
                                </div>
                              ) : null}
                              <div className="ps-slist">
                                {chSteps.shown.map((item: ProcessStepItem) => (
                                  <StepRow
                                    key={item.key}
                                    item={item}
                                    totalSteps={model.totalSteps}
                                    maxDur={model.maxStepDur}
                                    expanded={openStepKey === item.key}
                                    onToggle={toggleStep}
                                  />
                                ))}
                              </div>
                            </div>
                          ) : (
                            <button
                              type="button"
                              className="ps-tpill"
                              aria-expanded={false}
                              data-testid="process-tool-pill"
                              onClick={() => toggleChapterTools(ch.id, false)}
                            >
                              <span className="ps-tpill-ico" aria-hidden="true">{ICON[firstKind] ?? ICON.command}</span>
                              <span>
                                {ch.lead ? '前置工具' : '工具'} {ch.steps.length} · {fmtStepDur(ch.toolSec)}
                              </span>
                              {ch.hasFailed ? <span className="ps-fail-tag">含出错</span> : null}
                              {!ch.hasFailed && ch.slowestSec >= PILL_SLOW_TAG_SEC ? (
                                <span className="ps-slow-tag">含慢步骤 {fmtStepDur(ch.slowestSec)}</span>
                              ) : null}
                              <ChevronRight />
                            </button>
                          )
                        ) : null}
                      </div>
                    </div>
                  );
                })
              ) : (
                <div className="ps-empty">本轮没有符合筛选条件的步骤</div>
              )}
            </div>
          ) : (
            <div className="ps-plain">
              {plainSlice.earlierCount > 0 ? (
                <div className="ps-fold-row">
                  <button
                    type="button"
                    className="ps-fold-btn"
                    aria-expanded={earlierOpen}
                    data-testid="live-progress-toggle"
                    onClick={() => {
                      if (!earlierOpen) {
                        setEarlierOpen(true);
                        setPlainLimit(STEPS_PAGE_SIZE);
                      } else {
                        setPlainLimit((n: number) => n + STEPS_PAGE_SIZE);
                      }
                    }}
                  >
                    <ChevronRight />
                    {plainSlice.earlierCount > STEPS_PAGE_SIZE
                      ? `展开较早 ${STEPS_PAGE_SIZE} 步（还剩 ${plainSlice.earlierCount} 步 / 共 ${plainFilteredSteps.length} 步）`
                      : `展开较早 ${plainSlice.earlierCount} 步（共 ${plainFilteredSteps.length} 步）`}
                  </button>
                  {plainSlice.earlierCount > STEPS_PAGE_SIZE ? (
                    <button
                      type="button"
                      className="ps-more-btn"
                      data-testid="expand-all-steps-btn"
                      onClick={() => {
                        setEarlierOpen(true);
                        setPlainLimit(plainFilteredSteps.length);
                      }}
                    >
                      全部展开
                    </button>
                  ) : null}
                </div>
              ) : earlierOpen && !slowOnly && plainFilteredSteps.length > 12 ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => {
                    setEarlierOpen(false);
                    setPlainLimit(STEPS_PAGE_SIZE);
                  }}
                >
                  <ChevronDown />
                  收起较早步骤
                </button>
              ) : null}
              <div className="ps-slist">
                {plainSlice.shown.map((item: ProcessStepItem) => (
                  <StepRow
                    key={item.key}
                    item={item}
                    totalSteps={model.totalSteps}
                    maxDur={model.maxStepDur}
                    expanded={openStepKey === item.key}
                    onToggle={toggleStep}
                  />
                ))}
              </div>
            </div>
          )}

          {footer ? <div className="ps-foot">{footer}</div> : null}
        </div>
      ) : null}
    </div>
  );
};

/** 兼容入口：保留旧导出名，内部直接走方案 1 收窄全宽步骤流（不再渲染横向大甘特） */
export const Waterfall: React.FC<{ steps: StepView[]; live: boolean; rows?: number }> = ({ steps, live }) => (
  <ProcessStream steps={steps} live={live} collapsible={false} />
);
