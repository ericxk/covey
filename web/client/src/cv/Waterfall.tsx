import React, { useEffect, useMemo, useState } from 'react';
import { Bot, ChevronDown, ChevronRight, Circle, FileText, Globe, Lightbulb, Pencil, Search, Terminal } from 'lucide-react';
import type { StepView, TurnProgressNote } from '@shared/api.interface';
import { STEP_CLS } from './lib';
import { fmtDur, shortWhen } from './format';
import { Md } from './Md';
import { Dot, useTick } from './ui';
import {
  PILL_SLOW_TAG_SEC,
  SLOW_STEP_SEC,
  buildProcessModel,
  filterChaptersSlow,
  fmtStepDur,
  sliceChapters,
  slicePlainSteps,
  stepParts,
  type ProcessChapter,
  type ProcessStepItem,
} from './processStream';

export { stepParts } from './processStream';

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

const StepRow: React.FC<{
  item: ProcessStepItem;
  maxDur: number;
  expanded: boolean;
  onToggle: () => void;
}> = ({ item, maxDur, expanded, onToggle }) => {
  const { step, parts, dur, running, slow, failed } = item;
  const pct: number = Math.max(4, Math.min(100, (dur / Math.max(maxDur, 1)) * 100));
  const durLabel: string = running ? `已跑 ${Math.max(1, Math.round(dur))} 秒` : failed ? '出错' : fmtStepDur(dur);
  const fullName: string = parts.name.startsWith('…/') && parts.more ? parts.more : parts.name;
  const extraCmd: string = parts.more && !(parts.name.startsWith('…/') && parts.more) ? parts.more : '';
  return (
    <div className="ps-sitem">
      <button
        type="button"
        className={`ps-srow${running ? ' is-live' : ''}${failed ? ' fail' : ''}${expanded ? ' on' : ''}`}
        aria-expanded={expanded}
        onClick={onToggle}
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
};

export interface ProcessStreamProps {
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
 * - 整块收窄至 660px 舒适阅读宽度，彻底淘汰空旷横向甘特与 280px 固定高度嵌套滚框；
 * - 中文进展为主时间线章节，每段触发的 1–3 个工具收成轻胶囊挂在对应章节下方，点击原地展开全宽步骤行与 64px 耗时微条；
 * - 无中文进展的纯工具轮次自动呈现为 660px 收窄紧凑全宽步骤流，支持按需筛选 ≥5 秒慢步骤与点击查看原命令。
 */
export const ProcessStream: React.FC<ProcessStreamProps> = ({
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
  const now: number = useTick(live ? 1000 : 3600000);
  const model = useMemo(
    () =>
      buildProcessModel({
        steps,
        totalSteps,
        progressNotes,
        liveBody,
        live,
        startedAt,
        elapsed,
        now,
      }),
    [steps, totalSteps, progressNotes, liveBody, live, startedAt, elapsed, now],
  );

  const hasNarrative: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => !!c.text);
  const [cardOpen, setCardOpen] = useState<boolean>(() => !collapsible || hasNarrative);
  const [userToggledCard, setUserToggledCard] = useState<boolean>(false);
  const [earlierOpen, setEarlierOpen] = useState<boolean>(false);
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

  const filteredChapters: ProcessChapter[] = useMemo(
    () => filterChaptersSlow(model.chapters, slowOnly),
    [model.chapters, slowOnly],
  );
  const chapterSlice = useMemo(
    () => sliceChapters(filteredChapters, { live, brief, expandedEarlier: earlierOpen, slowOnly }),
    [filteredChapters, live, brief, earlierOpen, slowOnly],
  );

  const plainFilteredSteps: ProcessStepItem[] = useMemo(
    () => (slowOnly ? model.steps.filter((s: ProcessStepItem) => s.slow || s.failed || s.running) : model.steps),
    [model.steps, slowOnly],
  );
  const plainSlice = useMemo(
    () => slicePlainSteps(plainFilteredSteps, { expandedEarlier: earlierOpen, slowOnly }),
    [plainFilteredSteps, earlierOpen, slowOnly],
  );

  const hasCollapsibleToolGroups: boolean = model.mode === 'narrative' && model.chapters.some((c: ProcessChapter) => c.steps.length > 0);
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

  const canExpandBody: boolean = model.chapters.length > 0 || model.steps.length > 0 || !!footer;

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
        {cardOpen && (model.slowCount > 0 || hasCollapsibleToolGroups) ? (
          <div className="ps-actions">
            {model.slowCount > 0 ? (
              <button
                type="button"
                className={`ps-chip${slowOnly ? ' active' : ''}`}
                aria-pressed={slowOnly}
                data-testid="process-slow-filter"
                onClick={() => setSlowOnly((v: boolean) => !v)}
              >
                仅慢步骤 (&gt;{SLOW_STEP_SEC} 秒)
              </button>
            ) : null}
            {hasCollapsibleToolGroups ? (
              <button
                type="button"
                className={`ps-chip${allToolsOpen ? ' active' : ''}`}
                aria-pressed={allToolsOpen}
                data-testid="process-all-tools-toggle"
                onClick={() => {
                  const next = !allToolsOpen;
                  setAllToolsOpen(next);
                  setChOpenMap({});
                }}
              >
                {allToolsOpen ? '收起工具' : '全部工具'}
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
            <div className="wf-trunc" data-testid="steps-truncated-note">
              仅展示最近 {model.shownSteps} 步（共 {model.totalSteps} 步）
            </div>
          ) : null}

          {model.mode === 'narrative' ? (
            <div className="ps-stream">
              {chapterSlice.earlierCount > 0 ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={earlierOpen}
                  data-testid="live-progress-toggle"
                  onClick={() => setEarlierOpen(true)}
                >
                  <ChevronRight />
                  展开较早 {chapterSlice.earlierCount} 段进展
                  {chapterSlice.earlierSteps > 0 ? `（含 ${chapterSlice.earlierSteps} 个步骤）` : ''}
                </button>
              ) : earlierOpen && !slowOnly && filteredChapters.length > (live ? (brief ? 1 : 2) : 8) ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => setEarlierOpen(false)}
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
                              <div className="ps-slist">
                                {ch.steps.map((item: ProcessStepItem) => (
                                  <StepRow
                                    key={item.key}
                                    item={item}
                                    maxDur={model.maxStepDur}
                                    expanded={openStepKey === item.key}
                                    onToggle={() => setOpenStepKey((cur: string) => (cur === item.key ? '' : item.key))}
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
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={earlierOpen}
                  data-testid="live-progress-toggle"
                  onClick={() => setEarlierOpen(true)}
                >
                  <ChevronRight />
                  展开较早 {plainSlice.earlierCount} 步（共 {plainFilteredSteps.length} 步）
                </button>
              ) : earlierOpen && !slowOnly && plainFilteredSteps.length > 12 ? (
                <button
                  type="button"
                  className="ps-fold-btn"
                  aria-expanded={true}
                  data-testid="live-progress-toggle"
                  onClick={() => setEarlierOpen(false)}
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
                    maxDur={model.maxStepDur}
                    expanded={openStepKey === item.key}
                    onToggle={() => setOpenStepKey((cur: string) => (cur === item.key ? '' : item.key))}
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
