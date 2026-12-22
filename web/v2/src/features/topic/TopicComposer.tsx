/**
 * Covey 2.0 聊天框主组件（TopicComposer）：
 * - 底栏默认只展示真实配置（本话题观测模型，无模型写「沿用当前配置」，无强度数据时不亮档位）；
 * - 本页预览不写 localStorage，换话题或刷新即回真实值，选了预览时在底栏胶囊直接标「预览」；
 * - 三态运行栏（空闲 ↑ / 运行空草稿 ↺ 停并重改 + ■ 停止 / 运行有草稿 提示条单停止钮 + 排队 + ↑）；
 * - 按话题保存草稿，发送途中不清空新打的字，手机 390px 收起态点 ■ 不弹键盘。
 */
import * as React from 'react';
import {
  AlertTriangle,
  ArrowUp,
  ChevronDown,
  Loader2,
  RotateCcw,
  Square,
  Zap,
} from 'lucide-react';
import type { AccountEntity, TurnEntity } from '@v2/shared';
import {
  cn,
  Drawer,
  DrawerContent,
  DrawerTitle,
  DrawerTrigger,
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@v2/ui';
import { useImeGuard } from '../runtime/sharedHelpers';
import {
  buildComposerCatalog,
  clampEffortIndex,
  EFFORT_LEVELS,
  filterAndGroupModels,
  filterHarnesses,
  getEffortSpec,
  resolveComposerActionState,
  resolveComposerPlaceholder,
  resolveRunningStripText,
  type ComposerHarnessOption,
  type ComposerModelOption,
} from './composerLogic';
import { topicDraftStore, useTopicDraft } from './composerDrafts';
import { ComposerHarnessPanel, ComposerModelPanel, statusDotClass } from './ComposerPanels';
import './composer.css';

export interface TopicComposerProps {
  topicId: string;
  projectTitle?: string | null;
  accounts: readonly AccountEntity[];
  turns: readonly TurnEntity[];
  hasRunning: boolean;
  isStopping: boolean;
  runningJobId: string;
  runningStageLabel?: string | null;
  canStop: boolean;
  canStopAndRecall: boolean;
  openQuestionCount: number;
  sending: boolean;
  recallFocusSeq: number;
  oldPageUrl?: string | null;
  onSend: (originTopicId: string, text: string, delivery?: 'steer' | 'queue') => Promise<boolean>;
  onStop: () => Promise<boolean>;
  onStopAndRecall: () => Promise<void>;
}

type OpenOverlay = null | 'harness' | 'model';
type ModelPanelView = 'effort' | 'list';

function useIsMobileViewport(): boolean {
  const read = (): boolean =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(max-width: 767px)').matches;
  const [mobile, setMobile] = React.useState(read);

  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(max-width: 767px)');
    const sync = (): void => setMobile(mq.matches);
    sync();
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);

  return mobile;
}

export function TopicComposer({
  topicId,
  projectTitle,
  accounts,
  turns,
  hasRunning,
  isStopping,
  runningJobId,
  runningStageLabel,
  canStop,
  canStopAndRecall,
  openQuestionCount,
  sending,
  recallFocusSeq,
  oldPageUrl,
  onSend,
  onStop,
  onStopAndRecall,
}: TopicComposerProps): React.ReactElement {
  const ime = useImeGuard();
  const isMobile = useIsMobileViewport();
  const [inputText, setInputText] = useTopicDraft(topicId);

  const catalog = React.useMemo(
    () => buildComposerCatalog(accounts, turns),
    [accounts, turns],
  );

  const [openPop, setOpenPop] = React.useState<OpenOverlay>(null);
  const [modelView, setModelView] = React.useState<ModelPanelView>('effort');
  const [harnessQuery, setHarnessQuery] = React.useState('');
  const [modelQuery, setModelQuery] = React.useState('');
  const [mobileExpanded, setMobileExpanded] = React.useState(false);
  const [recallingBusy, setRecallingBusy] = React.useState(false);

  // 本页预览态仅存内存，换话题或刷新页面立即回到真实值，绝不写 localStorage
  const [previewHarnessId, setPreviewHarnessId] = React.useState<string | null>(null);
  const [previewModelId, setPreviewModelId] = React.useState<string | null>(null);
  const [previewEffortIdx, setPreviewEffortIdx] = React.useState<number | null>(null);
  const [previewFastMode, setPreviewFastMode] = React.useState(false);

  const composerRef = React.useRef<HTMLDivElement | null>(null);
  const boxRef = React.useRef<HTMLFormElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const activeTopicIdRef = React.useRef(topicId);
  activeTopicIdRef.current = topicId;

  // 切话题时重置弹层与本页预览态，但保留各话题独立草稿
  React.useEffect(() => {
    setOpenPop(null);
    setModelView('effort');
    setHarnessQuery('');
    setModelQuery('');
    setMobileExpanded(false);
    setPreviewHarnessId(null);
    setPreviewModelId(null);
    setPreviewEffortIdx(null);
    setPreviewFastMode(false);
  }, [topicId]);

  // 停并重改在当前话题落定回填后，展开并聚焦输入框
  React.useEffect(() => {
    if (recallFocusSeq <= 0) return;
    setMobileExpanded(true);
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, [recallFocusSeq]);

  const previewHarness = React.useMemo<ComposerHarnessOption | null>(
    () => (previewHarnessId ? catalog.harnesses.find((h) => h.id === previewHarnessId) ?? null : null),
    [catalog.harnesses, previewHarnessId],
  );

  const displayModel = React.useMemo<ComposerModelOption | null>(() => {
    if (previewModelId) {
      const hit = catalog.observedModels.find((m) => m.id === previewModelId);
      if (hit) return hit;
    }
    return catalog.latestObservedModel;
  }, [catalog.latestObservedModel, catalog.observedModels, previewModelId]);

  const activeEffort = previewEffortIdx !== null ? getEffortSpec(previewEffortIdx) : null;
  const hasModelPreview = Boolean(
    (previewModelId && previewModelId !== catalog.latestObservedModel?.id) ||
      previewEffortIdx !== null ||
      previewFastMode,
  );
  const hasAnyPreview = Boolean(previewHarness || hasModelPreview);

  const hasDraft = inputText.trim().length > 0;
  const isMobileCollapsed = isMobile && !mobileExpanded && !hasDraft && openPop === null;

  const actionState = React.useMemo(
    () =>
      resolveComposerActionState({
        hasRunning,
        isStopping,
        hasDraft,
        sending: sending || recallingBusy,
        canStop,
        canStopAndRecall,
      }),
    [canStop, canStopAndRecall, hasDraft, hasRunning, isStopping, recallingBusy, sending],
  );

  React.useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    if (isMobileCollapsed) {
      el.style.height = '26px';
      return;
    }
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
  }, [inputText, isMobileCollapsed]);

  React.useEffect(() => {
    if (!isMobile || !mobileExpanded || hasDraft || openPop !== null) return undefined;
    const onPointerDown = (e: PointerEvent): void => {
      const root = composerRef.current;
      if (!root) return;
      if (e.target instanceof Node && root.contains(e.target)) return;
      setMobileExpanded(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [hasDraft, isMobile, mobileExpanded, openPop]);

  const handleOverlayChange = React.useCallback((which: Exclude<OpenOverlay, null>, next: boolean) => {
    if (next) {
      setMobileExpanded(true);
      if (which === 'model') {
        setModelView('effort');
        setModelQuery('');
      } else {
        setHarnessQuery('');
      }
      setOpenPop(which);
      return;
    }
    setOpenPop((cur) => (cur === which ? null : cur));
  }, []);

  const submitDraft = async (mode: 'normal' | 'steer' | 'queue'): Promise<void> => {
    const originTopicId = topicId;
    const rawSnapshot = inputText;
    const clean = rawSnapshot.trim();
    if (!clean || sending || recallingBusy) return;
    const delivery = hasRunning ? (mode === 'queue' ? 'queue' : 'steer') : undefined;
    const ok = await onSend(originTopicId, clean, delivery);
    if (!ok) return;
    // 只在原话题草稿内容仍与发送瞬间一致时清空，避免误清发送途中新打的字或别的话题草稿
    const cleared = topicDraftStore.clearIfUnchanged(originTopicId, rawSnapshot);
    if (cleared && isMobile && activeTopicIdRef.current === originTopicId) {
      setMobileExpanded(false);
    }
  };

  const handleRecallClick = async (): Promise<void> => {
    if (recallingBusy || actionState.stopRecallDisabled) return;
    setRecallingBusy(true);
    try {
      await onStopAndRecall();
    } finally {
      setRecallingBusy(false);
    }
  };

  const filteredHarnesses = React.useMemo(
    () => filterHarnesses(catalog.harnesses, harnessQuery),
    [catalog.harnesses, harnessQuery],
  );
  const groupedModels = React.useMemo(
    () => filterAndGroupModels(catalog.observedModels, modelQuery),
    [catalog.observedModels, modelQuery],
  );
  const filteredModelCount = React.useMemo(
    () => groupedModels.reduce((sum, g) => sum + g.items.length, 0),
    [groupedModels],
  );

  const placeholder = resolveComposerPlaceholder({
    hasRunning,
    isStopping,
    openQuestionCount,
    compact: isMobile,
  });
  const runStripText = resolveRunningStripText({
    runningJobId,
    isStopping,
    stageLabel: runningStageLabel,
  });

  const harnessPanel = (
    <ComposerHarnessPanel
      catalog={catalog}
      filteredHarnesses={filteredHarnesses}
      previewHarnessId={previewHarnessId}
      query={harnessQuery}
      oldPageUrl={oldPageUrl}
      onQueryChange={setHarnessQuery}
      onSelectHarness={(h) => {
        setPreviewHarnessId(h.id);
        setOpenPop(null);
      }}
      onResetPreview={() => {
        setPreviewHarnessId(null);
        setOpenPop(null);
      }}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
    />
  );

  const modelPanel = (
    <ComposerModelPanel
      view={modelView}
      previewHarness={previewHarness}
      displayModel={displayModel}
      observedModels={catalog.observedModels}
      groupedModels={groupedModels}
      filteredModelCount={filteredModelCount}
      previewEffortIdx={previewEffortIdx}
      fastMode={previewFastMode}
      hasModelPreview={hasModelPreview}
      query={modelQuery}
      oldPageUrl={oldPageUrl}
      onViewChange={setModelView}
      onQueryChange={setModelQuery}
      onSelectModel={(m) => {
        setPreviewModelId(m.id);
        setModelView('effort');
      }}
      onSelectEffort={(idx) => {
        setPreviewEffortIdx(clampEffortIndex(idx, EFFORT_LEVELS.length));
      }}
      onToggleFast={() => setPreviewFastMode((cur) => !cur)}
      onResetPreview={() => {
        setPreviewModelId(null);
        setPreviewEffortIdx(null);
        setPreviewFastMode(false);
      }}
      onCompositionStart={ime.onCompositionStart}
      onCompositionEnd={ime.onCompositionEnd}
    />
  );

  const harnessTriggerButton = (
    <button
      type="button"
      data-composer-harness-btn="true"
      data-open={openPop === 'harness' ? 'true' : 'false'}
      data-preview-active={previewHarness ? 'true' : 'false'}
      aria-label={
        previewHarness
          ? `Harness 本页预览：${previewHarness.name}`
          : '查看 Harness（当前默认配置）'
      }
      title={
        previewHarness
          ? `${previewHarness.name}（仅本页预览，未生效）`
          : 'Harness 列表（切换请到旧页面）'
      }
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide"
    >
      <span
        style={previewHarness ? { backgroundColor: `var(${previewHarness.badgeVar})` } : undefined}
        data-default={previewHarness ? 'false' : 'true'}
        className="v2-comp-harness-badge"
        aria-hidden="true"
      >
        {previewHarness ? previewHarness.icon : 'H'}
      </span>
      <span className="v2-comp-harness-name">
        {previewHarness ? previewHarness.name : '默认 Harness'}
      </span>
      {previewHarness ? (
        <span data-composer-preview-badge="harness" className="v2-comp-preview-tag">
          预览
        </span>
      ) : null}
      {previewHarness &&
      (previewHarness.availability === 'degraded' || previewHarness.availability === 'offline') ? (
        <span
          className={cn('size-1.5 rounded-full', statusDotClass(previewHarness.availability))}
          aria-hidden="true"
        />
      ) : null}
      <ChevronDown className="size-3 shrink-0 text-ink-3" aria-hidden="true" />
    </button>
  );

  const modelLabel = displayModel ? displayModel.name : '沿用当前配置';

  const modelTriggerButton = (
    <button
      type="button"
      data-composer-model-btn="true"
      data-open={openPop === 'model' ? 'true' : 'false'}
      data-effort-level={activeEffort?.key ?? 'unset'}
      data-fast-active={previewFastMode ? 'true' : 'false'}
      data-preview-active={hasModelPreview ? 'true' : 'false'}
      aria-label={
        activeEffort
          ? `模型与思考强度：${modelLabel}，预览档位 ${activeEffort.label}`
          : `当前模型：${modelLabel}`
      }
      title={
        displayModel
          ? `${displayModel.name}（${displayModel.id}）`
          : '本话题尚未记录模型，沿用当前配置'
      }
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide min-w-0 shrink"
    >
      <span className="v2-comp-model-name">{modelLabel}</span>
      {previewFastMode ? (
        <Zap
          className="size-3 shrink-0 fill-current text-warn"
          aria-label="极速模式预览"
        />
      ) : null}
      {activeEffort ? (
        <span className="v2-eff-tag" data-effort={activeEffort.key}>
          <span className="v2-eff-tag-dot" aria-hidden="true" />
          <span>{activeEffort.label}</span>
        </span>
      ) : null}
      {hasModelPreview ? (
        <span data-composer-preview-badge="model" className="v2-comp-preview-tag">
          预览
        </span>
      ) : null}
      <ChevronDown className="size-3 shrink-0 text-ink-3" aria-hidden="true" />
    </button>
  );

  return (
    <div ref={composerRef} className="v2-comp-dock">
      {/* 待答问题卡提醒条 */}
      {openQuestionCount > 0 ? (
        <div
          data-question-blocks-hint="true"
          className="mb-2 flex items-center gap-2 rounded-ctl border border-warn-line bg-warn-tint/80 px-3 py-1.5 text-[12px] text-warn-ink"
        >
          <AlertTriangle className="size-3.5 shrink-0" />
          <span>
            上方有待你处理的问题卡，请优先在卡片里直接作答；普通话题直接发话可能会被主进程提示先回卡片。
          </span>
        </div>
      ) : null}

      {/* 运行态顶部轻量提示条：有草稿时在此放置唯一停止钮（桌面与手机一致） */}
      {actionState.showRunStrip ? (
        <div data-composer-run-strip="true" className="v2-comp-run-strip">
          <span className="flex min-w-0 items-center gap-2">
            <span className="size-2 shrink-0 rounded-full bg-brand" aria-hidden="true" />
            <span className="truncate">{runStripText}</span>
          </span>
          {actionState.showStripStop ? (
            <button
              type="button"
              disabled={actionState.stripStopDisabled}
              data-composer-strip-stop="true"
              aria-label={isStopping ? '正在停止' : '停止当前任务'}
              onClick={() => void onStop()}
              className="v2-focus v2-hit inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-full border-0 bg-transparent px-2 py-0.5 text-[12px] font-semibold text-inherit hover:bg-hover disabled:cursor-not-allowed disabled:opacity-40"
            >
              {isStopping ? (
                <Loader2 className="v2-spin size-3" />
              ) : (
                <Square className="size-2.5 fill-current" />
              )}
              <span>{isStopping ? '正在停' : '停止'}</span>
            </button>
          ) : null}
        </div>
      ) : null}

      {/* 核心输入胶囊盒 */}
      <form
        ref={boxRef}
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft(actionState.sendActionKind);
        }}
        data-topic-composer={topicId}
        data-composer-mode={actionState.mode}
        data-mobile-collapsed={isMobileCollapsed ? 'true' : 'false'}
        onClick={(e) => {
          if (!isMobileCollapsed) return;
          if (e.target instanceof Element && e.target.closest('button, a, [role="button"]')) return;
          setMobileExpanded(true);
          requestAnimationFrame(() => textareaRef.current?.focus());
        }}
        className="v2-comp-box"
      >
        <textarea
          ref={textareaRef}
          rows={1}
          value={inputText}
          onFocus={() => {
            if (isMobile) setMobileExpanded(true);
          }}
          onChange={(e) => setInputText(e.target.value)}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          onKeyDown={(e) => {
            if (ime.isComposing(e)) return;
            if (e.key === 'Escape') {
              if (openPop !== null) {
                e.preventDefault();
                setOpenPop(null);
              } else if (isMobile && !hasDraft) {
                setMobileExpanded(false);
                textareaRef.current?.blur();
              }
              return;
            }
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              void submitDraft(hasRunning ? 'queue' : 'normal');
              return;
            }
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              void submitDraft(actionState.sendActionKind);
            }
          }}
          data-topic-input={topicId}
          placeholder={placeholder}
          className="v2-comp-ta"
        />

        <div className="v2-comp-bar">
          {/* 左侧 / 中间：独立 Harness 胶囊 + 合体模型/思考滑块胶囊 */}
          <div className="v2-comp-group v2-comp-mob-hide min-w-0 flex-1">
            {isMobile ? (
              <Drawer
                side="bottom"
                open={openPop === 'harness'}
                onOpenChange={(next) => handleOverlayChange('harness', next)}
              >
                <DrawerTrigger render={harnessTriggerButton} />
                <DrawerContent
                  noPadding
                  closable={false}
                  className="rounded-t-[22px]"
                  data-composer-overlay="harness"
                >
                  <DrawerTitle className="sr-only">选择 Harness</DrawerTitle>
                  <div className="overflow-y-auto px-4 pt-3 pb-5">{harnessPanel}</div>
                </DrawerContent>
              </Drawer>
            ) : (
              <Popover
                open={openPop === 'harness'}
                onOpenChange={(next) => handleOverlayChange('harness', next)}
              >
                <PopoverTrigger render={harnessTriggerButton} />
                <PopoverContent
                  anchor={boxRef}
                  side="top"
                  align="start"
                  sideOffset={10}
                  data-composer-overlay="harness"
                  className="v2-comp-popover w-[336px] rounded-[20px] border border-line p-3"
                >
                  {harnessPanel}
                </PopoverContent>
              </Popover>
            )}

            {isMobile ? (
              <Drawer
                side="bottom"
                open={openPop === 'model'}
                onOpenChange={(next) => handleOverlayChange('model', next)}
              >
                <DrawerTrigger render={modelTriggerButton} />
                <DrawerContent
                  noPadding
                  closable={false}
                  className="rounded-t-[22px]"
                  data-composer-overlay="model"
                >
                  <DrawerTitle className="sr-only">模型与思考强度</DrawerTitle>
                  <div className="overflow-y-auto px-4 pt-3 pb-5">{modelPanel}</div>
                </DrawerContent>
              </Drawer>
            ) : (
              <Popover
                open={openPop === 'model'}
                onOpenChange={(next) => handleOverlayChange('model', next)}
              >
                <PopoverTrigger render={modelTriggerButton} />
                <PopoverContent
                  anchor={boxRef}
                  side="top"
                  align="start"
                  alignOffset={120}
                  sideOffset={10}
                  data-composer-overlay="model"
                  className="v2-comp-popover w-[344px] rounded-[20px] border border-line p-3"
                >
                  {modelPanel}
                </PopoverContent>
              </Popover>
            )}
          </div>

          {/* 右侧：Covey 三态运行动作栏 */}
          <div className="v2-comp-group shrink-0">
            {actionState.showStopRecall ? (
              <button
                type="button"
                disabled={actionState.stopRecallDisabled}
                data-composer-recall="true"
                aria-label="停并重改"
                title="停并重改：确认停下后把刚发的话放回输入框"
                onClick={(e) => {
                  e.stopPropagation();
                  void handleRecallClick();
                }}
                className="v2-comp-act v2-comp-act-circle v2-focus v2-hit"
              >
                {recallingBusy ? (
                  <Loader2 className="v2-spin size-4" />
                ) : (
                  <RotateCcw className="size-4" />
                )}
              </button>
            ) : null}

            {actionState.showStop ? (
              <button
                type="button"
                disabled={actionState.stopDisabled}
                data-composer-stop="true"
                aria-label={isStopping ? '正在停止' : '停止当前任务'}
                title={
                  isStopping
                    ? '正在停止当前任务…'
                    : canStop
                      ? '停止当前任务'
                      : '等待分配任务号，暂不可停止'
                }
                onClick={(e) => {
                  e.stopPropagation();
                  void onStop();
                }}
                className="v2-comp-act v2-comp-act-circle v2-comp-act-stop v2-focus v2-hit"
              >
                {isStopping ? (
                  <Loader2 className="v2-spin size-3.5" />
                ) : (
                  <Square className="size-3 fill-current" />
                )}
              </button>
            ) : null}

            {actionState.showQueue ? (
              <button
                type="button"
                disabled={actionState.queueDisabled}
                data-composer-queue="true"
                aria-label="排到下一轮"
                title="排到下一轮执行（⌘Enter）"
                onClick={(e) => {
                  e.stopPropagation();
                  void submitDraft('queue');
                }}
                className="v2-comp-act v2-focus v2-hit"
              >
                <span>排队</span>
                <span className="hidden font-mono text-[10.5px] text-ink-3 md:inline">⌘↵</span>
              </button>
            ) : null}

            {actionState.showSend ? (
              <button
                type="submit"
                disabled={actionState.sendDisabled}
                data-topic-send={topicId}
                data-send-kind={actionState.sendActionKind}
                aria-label={
                  actionState.sendActionKind === 'steer'
                    ? '补充进当前轮'
                    : actionState.sendActionKind === 'queue'
                      ? '排到下一轮发送'
                      : '发送'
                }
                title={
                  actionState.sendActionKind === 'steer'
                    ? '补充进当前轮（Enter）'
                    : actionState.sendActionKind === 'queue'
                      ? '当前轮正在停，将排到下一轮（Enter）'
                      : '发送（Enter）'
                }
                onClick={(e) => e.stopPropagation()}
                className="v2-comp-act v2-comp-act-circle v2-comp-act-pri v2-focus v2-hit"
              >
                {sending ? (
                  <Loader2 className="v2-spin size-4" />
                ) : (
                  <ArrowUp className="size-4" strokeWidth={2.2} />
                )}
              </button>
            ) : null}
          </div>
        </div>
      </form>

      {/* 桌面轻量下托盘（手机端自动隐藏以省垂直空间） */}
      <div className="v2-comp-subtray">
        <div className="flex min-w-0 items-center gap-2 truncate">
          <span>作用域：{projectTitle ? `专项「${projectTitle}」` : '普通话题'}</span>
          <span aria-hidden="true">·</span>
          <span>
            {hasAnyPreview
              ? '含本页预览项，刷新后恢复'
              : '切换配置请到旧页面'}
          </span>
        </div>
        <div className="shrink-0 font-mono text-[11px] text-ink-3">
          {hasRunning
            ? isStopping
              ? 'Enter 排队 · Shift+Enter 换行'
              : 'Enter 补充 · ⌘Enter 排队'
            : 'Enter 发送 · Shift+Enter 换行'}
        </div>
      </div>
    </div>
  );
}
