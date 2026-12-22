/**
 * Covey 2.0 升级版聊天框（TopicComposer）：
 * 1) 底栏独立 Harness 胶囊（带实时账号可用状态与网关额度摘要、设为默认预览）；
 * 2) 合体「模型 + 5 档温感思考强度滑块」胶囊（底栏颜色随档位跳变，弹层首屏滑块+极速+默认，顶卡原地翻页进入 ‹ 选择模型）；
 * 3) Covey 三态运行动作栏（空闲 ↑ / 运行无草稿 ↺ 停并重改 + ■ 停止 / 运行有草稿 排队 + ↑ 补充进本轮）；
 * 4) 手机 390px 两态收放（未聚焦单行胶囊、聚焦二行且 Harness 缩纯图标）与全宽贴底抽屉。
 */
import * as React from 'react';
import {
  AlertTriangle,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Info,
  Loader2,
  Pin,
  RefreshCw,
  RotateCcw,
  Search,
  Square,
  Zap,
} from 'lucide-react';
import { toast } from 'sonner';
import type { AccountEntity, TurnEntity } from '@v2/shared';
import {
  Badge,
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
  CAPABILITY_DOT_VARS,
  clampEffortIndex,
  EFFORT_LEVELS,
  filterAndGroupModels,
  filterHarnesses,
  getEffortSpec,
  loadComposerPreviewPrefs,
  resolveComposerActionState,
  resolveComposerPlaceholder,
  resolveLatestObservedModel,
  resolveRunningStripText,
  saveComposerPreviewPrefs,
  type ComposerHarnessOption,
  type ComposerModelOption,
} from './composerLogic';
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
  oldPageUrl?: string | null;
  onSend: (text: string, delivery?: 'steer' | 'queue') => Promise<boolean>;
  onStop: () => Promise<boolean>;
  onStopAndRecall: () => Promise<string | null>;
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

function statusDotClass(availability: ComposerHarnessOption['availability']): string {
  if (availability === 'available') return 'bg-ok';
  if (availability === 'degraded') return 'bg-warn';
  if (availability === 'offline') return 'bg-err';
  return 'bg-line-strong';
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
  oldPageUrl,
  onSend,
  onStop,
  onStopAndRecall,
}: TopicComposerProps): React.ReactElement {
  const ime = useImeGuard();
  const isMobile = useIsMobileViewport();

  const observedModel = React.useMemo(() => resolveLatestObservedModel(turns), [turns]);
  const catalog = React.useMemo(
    () => buildComposerCatalog(accounts, observedModel),
    [accounts, observedModel],
  );

  const [inputText, setInputText] = React.useState('');
  const [openPop, setOpenPop] = React.useState<OpenOverlay>(null);
  const [modelView, setModelView] = React.useState<ModelPanelView>('effort');
  const [harnessQuery, setHarnessQuery] = React.useState('');
  const [modelQuery, setModelQuery] = React.useState('');
  const [mobileExpanded, setMobileExpanded] = React.useState(false);
  const [refreshSpin, setRefreshSpin] = React.useState(false);
  const [recalling, setRecalling] = React.useState(false);

  const [harnessId, setHarnessId] = React.useState<string>(catalog.initialHarnessId);
  const [modelId, setModelId] = React.useState<string>(catalog.initialModelId);
  const [effortIdx, setEffortIdx] = React.useState<number>(catalog.initialEffortIdx);
  const [fastMode, setFastMode] = React.useState<boolean>(false);
  const [pinnedHarnessId, setPinnedHarnessId] = React.useState<string | null>(null);
  const [pinnedModelId, setPinnedModelId] = React.useState<string | null>(null);
  const [userTouchedConfig, setUserTouchedConfig] = React.useState(false);

  const composerRef = React.useRef<HTMLDivElement | null>(null);
  const boxRef = React.useRef<HTMLFormElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const refreshTimerRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  const catalogInitRef = React.useRef({
    harnessId: catalog.initialHarnessId,
    modelId: catalog.initialModelId,
    effortIdx: catalog.initialEffortIdx,
  });
  catalogInitRef.current = {
    harnessId: catalog.initialHarnessId,
    modelId: catalog.initialModelId,
    effortIdx: catalog.initialEffortIdx,
  };

  // 切换话题时恢复本地预览偏好（若无则对齐最新观测模型），并重置草稿与弹层
  React.useEffect(() => {
    setInputText('');
    setOpenPop(null);
    setModelView('effort');
    setHarnessQuery('');
    setModelQuery('');
    setMobileExpanded(false);

    const init = catalogInitRef.current;
    const saved = loadComposerPreviewPrefs(topicId);
    if (saved) {
      setHarnessId(saved.harnessId ?? init.harnessId);
      setModelId(saved.modelId ?? init.modelId);
      setEffortIdx(saved.effortIdx ?? init.effortIdx);
      setFastMode(Boolean(saved.fast));
      setPinnedHarnessId(saved.pinnedHarnessId ?? null);
      setPinnedModelId(saved.pinnedModelId ?? null);
      setUserTouchedConfig(Boolean(saved.harnessId || saved.modelId));
    } else {
      setHarnessId(init.harnessId);
      setModelId(init.modelId);
      setEffortIdx(init.effortIdx);
      setFastMode(false);
      setPinnedHarnessId(null);
      setPinnedModelId(null);
      setUserTouchedConfig(false);
    }
  }, [topicId]);

  // 轮次异步拉回后若用户尚未手动调过预览配置，自动对齐话题观测到的真实模型
  React.useEffect(() => {
    if (userTouchedConfig) return;
    setHarnessId(catalog.initialHarnessId);
    setModelId(catalog.initialModelId);
    setEffortIdx(catalog.initialEffortIdx);
  }, [
    catalog.initialEffortIdx,
    catalog.initialHarnessId,
    catalog.initialModelId,
    userTouchedConfig,
  ]);

  React.useEffect(
    () => () => {
      if (refreshTimerRef.current !== null) clearTimeout(refreshTimerRef.current);
    },
    [],
  );

  const activeHarness = React.useMemo<ComposerHarnessOption>(
    () => catalog.harnesses.find((h) => h.id === harnessId) ?? catalog.harnesses[0],
    [catalog.harnesses, harnessId],
  );

  const activeModel = React.useMemo<ComposerModelOption>(
    () => activeHarness.models.find((m) => m.id === modelId) ?? activeHarness.models[0],
    [activeHarness, modelId],
  );

  const safeEffortIdx = clampEffortIndex(effortIdx, activeModel.supportedLevels);
  const activeEffort = getEffortSpec(safeEffortIdx);

  const hasDraft = inputText.trim().length > 0;
  const isMobileCollapsed = isMobile && !mobileExpanded && !hasDraft && openPop === null;

  const actionState = React.useMemo(
    () =>
      resolveComposerActionState({
        hasRunning,
        isStopping,
        hasDraft,
        sending: sending || recalling,
        canStop,
        canStopAndRecall,
      }),
    [canStop, canStopAndRecall, hasDraft, hasRunning, isStopping, recalling, sending],
  );

  const persistPreview = React.useCallback(
    (patch: {
      harnessId?: string;
      modelId?: string;
      effortIdx?: number;
      fast?: boolean;
      pinnedHarnessId?: string | null;
      pinnedModelId?: string | null;
    }) => {
      const nextHarness = patch.harnessId ?? activeHarness.id;
      const nextModel = patch.modelId ?? activeModel.id;
      const nextEffort = patch.effortIdx ?? safeEffortIdx;
      const nextFast = patch.fast ?? fastMode;
      const nextPinH =
        patch.pinnedHarnessId !== undefined ? patch.pinnedHarnessId : pinnedHarnessId;
      const nextPinM = patch.pinnedModelId !== undefined ? patch.pinnedModelId : pinnedModelId;
      saveComposerPreviewPrefs(topicId, {
        harnessId: nextHarness,
        modelId: nextModel,
        effortIdx: nextEffort,
        fast: nextFast,
        ...(nextPinH ? { pinnedHarnessId: nextPinH } : {}),
        ...(nextPinM ? { pinnedModelId: nextPinM } : {}),
      });
    },
    [
      activeHarness.id,
      activeModel.id,
      fastMode,
      pinnedHarnessId,
      pinnedModelId,
      safeEffortIdx,
      topicId,
    ],
  );

  // 自动调节输入盒高度（手机收起态锁定单行 26px，展开态 1 行起最高 168px）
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

  // 手机端点击聊天框外部且无草稿/无弹层时收起回单行胶囊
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

  const handleSelectHarness = (nextHarness: ComposerHarnessOption): void => {
    const nextModel = nextHarness.models[0];
    setUserTouchedConfig(true);
    setHarnessId(nextHarness.id);
    setModelId(nextModel.id);
    setEffortIdx(nextModel.defaultEffortIdx);
    persistPreview({
      harnessId: nextHarness.id,
      modelId: nextModel.id,
      effortIdx: nextModel.defaultEffortIdx,
    });
    setOpenPop(null);
  };

  const handleSelectModel = (nextModel: ComposerModelOption): void => {
    const nextEffort = clampEffortIndex(safeEffortIdx, nextModel.supportedLevels);
    setUserTouchedConfig(true);
    setModelId(nextModel.id);
    setEffortIdx(nextEffort);
    persistPreview({ modelId: nextModel.id, effortIdx: nextEffort });
    setModelView('effort');
  };

  const handleSelectEffort = (idx: number): void => {
    if (idx >= activeModel.supportedLevels) return;
    const clamped = clampEffortIndex(idx, activeModel.supportedLevels);
    setUserTouchedConfig(true);
    setEffortIdx(clamped);
    persistPreview({ effortIdx: clamped });
  };

  const handleToggleFast = (): void => {
    const next = !fastMode;
    setUserTouchedConfig(true);
    setFastMode(next);
    persistPreview({ fast: next });
  };

  const handlePinHarness = (): void => {
    const next = pinnedHarnessId === activeHarness.id ? null : activeHarness.id;
    setPinnedHarnessId(next);
    persistPreview({ pinnedHarnessId: next });
    toast.info(
      next
        ? `已在本页标记 ${activeHarness.name} 为预览默认；直连写入待接入，服务端默认配置未改`
        : '已取消本页默认 Harness 预览标记',
    );
  };

  const handlePinModel = (): void => {
    const next = pinnedModelId === activeModel.id ? null : activeModel.id;
    setPinnedModelId(next);
    persistPreview({ pinnedModelId: next });
    toast.info(
      next
        ? `已在本页标记 ${activeModel.name} 为预览默认；直连写入待接入，服务端默认配置未改`
        : '已取消本页默认模型预览标记',
    );
  };

  const handleRefreshCatalog = (): void => {
    setRefreshSpin(true);
    if (refreshTimerRef.current !== null) clearTimeout(refreshTimerRef.current);
    refreshTimerRef.current = setTimeout(() => {
      setRefreshSpin(false);
    }, 450);
    toast.info('直连模型目录刷新接口待接入，当前展示参考目录与本话题已观测模型');
  };

  const submitDraft = async (mode: 'normal' | 'steer' | 'queue'): Promise<void> => {
    const clean = inputText.trim();
    if (!clean || sending || recalling) return;
    const delivery = hasRunning ? (mode === 'queue' ? 'queue' : 'steer') : undefined;
    const ok = await onSend(clean, delivery);
    if (ok) {
      setInputText('');
      if (isMobile) setMobileExpanded(false);
    }
  };

  const handleRecallClick = async (): Promise<void> => {
    if (recalling || actionState.stopRecallDisabled) return;
    setRecalling(true);
    try {
      const text = await onStopAndRecall();
      if (text) {
        setInputText((cur) => (cur.trim() ? `${text}\n${cur}` : text));
        setMobileExpanded(true);
        requestAnimationFrame(() => textareaRef.current?.focus());
      }
    } finally {
      setRecalling(false);
    }
  };

  const filteredHarnesses = React.useMemo(
    () => filterHarnesses(catalog.harnesses, harnessQuery),
    [catalog.harnesses, harnessQuery],
  );
  const groupedModels = React.useMemo(
    () => filterAndGroupModels(activeHarness.models, modelQuery),
    [activeHarness.models, modelQuery],
  );
  const filteredModelCount = React.useMemo(
    () => groupedModels.reduce((sum, g) => sum + g.items.length, 0),
    [groupedModels],
  );

  const placeholder = resolveComposerPlaceholder({
    hasRunning,
    isStopping,
    openQuestionCount,
    harnessName: activeHarness.name,
    compact: isMobile,
  });
  const runStripText = resolveRunningStripText({
    harnessName: activeHarness.name,
    runningJobId,
    isStopping,
    stageLabel: runningStageLabel,
  });

  // ── 弹层内部视图（桌面 Popover 与手机贴底 Drawer 共用同一份内容） ──────────────

  const syncModeNotice = (
    <div
      data-composer-sync-notice="local_preview"
      className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page px-2.5 py-1.5 text-[11.5px] text-ink-3"
    >
      <span className="inline-flex min-w-0 items-center gap-1.5">
        <Info className="size-3.5 shrink-0 text-ink-3" />
        <span>仅本页预览 · 直连切换待接入</span>
      </span>
      {oldPageUrl ? (
        <a
          href={oldPageUrl}
          target="_blank"
          rel="noreferrer"
          className="v2-focus inline-flex shrink-0 items-center gap-0.5 font-medium text-brand-ink no-underline hover:underline"
        >
          <span>旧页面</span>
          <ExternalLink className="size-3" />
        </a>
      ) : null}
    </div>
  );

  const harnessPanel = (
    <div data-composer-panel="harness" className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-2 px-1">
        <span className="text-[13.5px] font-semibold text-ink">选择 Harness</span>
        {catalog.hasLiveAccounts ? (
          <Badge tone={catalog.availableCount > 0 ? 'ok' : 'warn'}>
            <span
              className={cn(
                'size-1.5 rounded-full',
                catalog.availableCount > 0 ? 'bg-ok' : 'bg-warn',
              )}
            />
            <span>{catalog.availableCount} 个可用</span>
          </Badge>
        ) : (
          <Badge tone="neutral">
            <span>参考目录 · {catalog.harnesses.length} 个</span>
          </Badge>
        )}
      </div>

      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-ink-3" />
        <input
          type="text"
          value={harnessQuery}
          onChange={(e) => setHarnessQuery(e.target.value)}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          data-harness-search="true"
          placeholder="搜索 Harness 或供应商…"
          className="v2-focus h-8.5 w-full rounded-full border border-line bg-field pr-3 pl-8.5 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-10 pointer-coarse:text-[16px]"
        />
      </div>

      <div className="flex max-h-[240px] flex-col gap-1 overflow-y-auto">
        {filteredHarnesses.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
            <span>没有匹配的 Harness</span>
            <button
              type="button"
              onClick={() => setHarnessQuery('')}
              className="v2-focus cursor-pointer rounded-full border border-line bg-surface px-3 py-1 text-[12px] font-medium text-ink hover:bg-hover"
            >
              清空搜索
            </button>
          </div>
        ) : (
          filteredHarnesses.map((h) => {
            const selected = h.id === activeHarness.id;
            const pinned = h.id === pinnedHarnessId;
            return (
              <button
                key={h.id}
                type="button"
                data-harness-option={h.id}
                aria-pressed={selected}
                onClick={() => handleSelectHarness(h)}
                className={cn(
                  'v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                  selected
                    ? 'border-line-strong bg-page'
                    : 'border-transparent bg-transparent hover:bg-hover',
                )}
              >
                <span
                  style={{ backgroundColor: `var(${h.badgeVar})` }}
                  className="inline-flex size-7.5 shrink-0 items-center justify-center rounded-[9px] text-[12.5px] font-semibold text-brand-fg"
                >
                  {h.icon}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                    <span className="truncate">{h.name}</span>
                    {pinned ? <Badge tone="neutral">默认预览</Badge> : null}
                  </span>
                  <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
                    {h.gatewaySummary}
                  </span>
                </span>
                {selected ? (
                  <Check className="size-4 shrink-0 text-brand-ink" />
                ) : (
                  <span
                    className={cn('size-2 shrink-0 rounded-full', statusDotClass(h.availability))}
                    aria-label={h.availability}
                  />
                )}
              </button>
            );
          })
        )}
      </div>

      <div className="flex flex-col gap-0.5 border-t border-line pt-2">
        <button
          type="button"
          data-composer-pin-harness="true"
          title={projectTitle ? `设为「${projectTitle}」默认 Harness` : '设为默认 Harness'}
          onClick={handlePinHarness}
          className="v2-focus flex w-full cursor-pointer items-center justify-between gap-2 rounded-[10px] border-0 bg-transparent px-2 py-1.5 text-left text-[12.5px] text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
        >
          <span className="truncate">{projectTitle ? '设为本专项默认 Harness' : '设为默认 Harness'}</span>
          <Badge tone={pinnedHarnessId === activeHarness.id ? 'brand' : 'neutral'}>
            {activeHarness.name}
          </Badge>
        </button>

        {oldPageUrl ? (
          <a
            href={oldPageUrl}
            target="_blank"
            rel="noreferrer"
            className="v2-focus flex w-full items-center justify-between gap-2 rounded-[10px] px-2 py-1.5 text-[12.5px] text-ink-2 no-underline hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <span>账号与额度明细</span>
            <ChevronRight className="size-3.5 text-ink-3" />
          </a>
        ) : (
          <button
            type="button"
            onClick={() => toast.info('账号与额度明细页将在后续批次接入直连工作台')}
            className="v2-focus flex w-full cursor-pointer items-center justify-between gap-2 rounded-[10px] border-0 bg-transparent px-2 py-1.5 text-[12.5px] text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <span>账号与额度明细</span>
            <ChevronRight className="size-3.5 text-ink-3" />
          </button>
        )}
      </div>

      {syncModeNotice}
    </div>
  );

  const modelPanel =
    modelView === 'effort' ? (
      <div data-composer-panel="model-effort" className="flex flex-col gap-3">
        {/* 顶卡：当前模型信息 + 原地切入 ‹ 选择模型 + 极速开关 + 固定默认 */}
        <div className="flex items-center gap-2.5 rounded-[14px] border border-line bg-page p-2.5">
          <span
            style={{ backgroundColor: `var(${activeHarness.badgeVar})` }}
            className="inline-flex size-7.5 shrink-0 items-center justify-center rounded-[9px] text-[12.5px] font-semibold text-brand-fg"
          >
            {activeHarness.icon}
          </span>

          <button
            type="button"
            data-open-model-list="true"
            onClick={() => {
              setModelQuery('');
              setModelView('list');
            }}
            className="v2-focus group min-w-0 flex-1 cursor-pointer border-0 bg-transparent p-0 text-left"
          >
            <div className="flex items-center gap-1 text-[13.5px] font-semibold text-ink group-hover:underline">
              <span className="truncate">{activeModel.name}</span>
              <ChevronRight className="size-3.5 shrink-0 text-ink-3" />
            </div>
            <div className="truncate text-[11.5px] text-ink-3">
              {activeHarness.name} · 切换模型
            </div>
          </button>

          <button
            type="button"
            aria-label="极速模式"
            aria-pressed={fastMode}
            data-composer-fast-toggle="true"
            title={fastMode ? '已开启极速模式（点击关闭）' : '极速模式（降低思考延迟）'}
            onClick={handleToggleFast}
            className={cn(
              'v2-focus v2-hit inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full border transition-colors',
              fastMode
                ? 'border-warn-line bg-warn-tint text-warn-ink'
                : 'border-transparent bg-transparent text-ink-3 hover:bg-hover hover:text-ink',
            )}
          >
            <Zap className={cn('size-4', fastMode && 'fill-current')} />
          </button>

          <button
            type="button"
            aria-label="固定默认模型"
            aria-pressed={pinnedModelId === activeModel.id}
            data-composer-pin-model="true"
            title={
              pinnedModelId === activeModel.id
                ? '已标记为本页预览默认（点击取消）'
                : '设为默认模型（本页预览）'
            }
            onClick={handlePinModel}
            className={cn(
              'v2-focus v2-hit inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full border transition-colors',
              pinnedModelId === activeModel.id
                ? 'border-brand-line bg-brand-tint text-brand-ink'
                : 'border-transparent bg-transparent text-ink-3 hover:bg-hover hover:text-ink',
            )}
          >
            <Pin className="size-4" />
          </button>
        </div>

        {/* 5 档温感思考强度滑块 */}
        <div className="flex flex-col gap-2 px-1">
          <div className="flex items-center justify-between gap-2 text-[12.5px]">
            <span className="inline-flex items-center gap-1.5 font-semibold text-ink">
              <span>思考强度</span>
              <span
                className="v2-eff-tag"
                data-effort={activeEffort.key}
                data-effort-pop-tag="true"
              >
                <span className="v2-eff-tag-dot" aria-hidden="true" />
                <span>{activeEffort.label}</span>
              </span>
            </span>
            <span className="text-[11.5px] text-ink-3">
              {safeEffortIdx === activeModel.defaultEffortIdx ? '✓ 推荐档位' : '自定义档位'}
            </span>
          </div>

          <div
            role="radiogroup"
            aria-label="思考强度档位"
            data-effort-slider="true"
            data-effort={activeEffort.key}
            onKeyDown={(e) => {
              if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
                e.preventDefault();
                handleSelectEffort(Math.min(activeModel.supportedLevels - 1, safeEffortIdx + 1));
              } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
                e.preventDefault();
                handleSelectEffort(Math.max(0, safeEffortIdx - 1));
              }
            }}
            className="v2-eff-track"
          >
            <div
              className="v2-eff-fill"
              style={{ width: `calc(${activeEffort.pct}% - 3px)` }}
              aria-hidden="true"
            />
            {EFFORT_LEVELS.map((spec) => {
              const supported = spec.index < activeModel.supportedLevels;
              const isCurrent = spec.index === safeEffortIdx;
              const state = isCurrent
                ? 'current'
                : spec.index < safeEffortIdx
                  ? 'active'
                  : 'inactive';
              return (
                <button
                  key={spec.key}
                  type="button"
                  role="radio"
                  aria-checked={isCurrent}
                  aria-label={spec.label}
                  disabled={!supported}
                  data-effort-stop={spec.key}
                  data-state={state}
                  onClick={() => handleSelectEffort(spec.index)}
                  className="v2-eff-stop v2-focus"
                >
                  <span className="v2-eff-stop-dot" aria-hidden="true" />
                </button>
              );
            })}
          </div>

          <div className="grid grid-cols-5 text-center text-[11.5px] text-ink-3">
            {EFFORT_LEVELS.map((spec) => {
              const supported = spec.index < activeModel.supportedLevels;
              const isCurrent = spec.index === safeEffortIdx;
              return (
                <span
                  key={spec.key}
                  className={cn(
                    isCurrent && 'font-semibold text-ink',
                    !supported && 'opacity-35',
                  )}
                >
                  {spec.label}
                </span>
              );
            })}
          </div>

          <p className="m-0 pt-0.5 text-[11.5px] leading-snug text-ink-3">{activeEffort.hint}</p>
        </div>

        {syncModeNotice}
      </div>
    ) : (
      /* 二级视图：同一弹层内原地翻页 ‹ 选择模型 */
      <div data-composer-panel="model-list" className="flex flex-col gap-2.5">
        <div className="flex items-center justify-between gap-2 px-0.5">
          <button
            type="button"
            data-back-to-effort="true"
            onClick={() => setModelView('effort')}
            className="v2-focus inline-flex cursor-pointer items-center gap-1 rounded-[8px] border-0 bg-transparent px-1 py-1 text-[13.5px] font-semibold text-ink hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
          >
            <ChevronLeft className="size-4" />
            <span>选择模型</span>
          </button>

          <div className="flex items-center gap-1.5">
            <Badge tone="neutral">
              {activeHarness.name} · {filteredModelCount} 个
            </Badge>
            <button
              type="button"
              aria-label="刷新模型目录"
              data-refresh-models="true"
              title="刷新模型目录"
              onClick={handleRefreshCatalog}
              className="v2-focus v2-hit inline-flex size-7 cursor-pointer items-center justify-center rounded-full border border-line bg-surface text-ink-2 hover:bg-hover hover:text-ink"
            >
              <RefreshCw className={cn('size-3.5', refreshSpin && 'v2-spin')} />
            </button>
          </div>
        </div>

        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-ink-3" />
          <input
            type="text"
            value={modelQuery}
            onChange={(e) => setModelQuery(e.target.value)}
            onCompositionStart={ime.onCompositionStart}
            onCompositionEnd={ime.onCompositionEnd}
            data-model-search="true"
            placeholder="搜索模型名称或版本号…"
            className="v2-focus h-8.5 w-full rounded-full border border-line bg-field pr-3 pl-8.5 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-10 pointer-coarse:text-[16px]"
          />
        </div>

        <div className="flex max-h-[260px] flex-col gap-1 overflow-y-auto">
          {groupedModels.length === 0 ? (
            <div className="flex flex-col items-center gap-2 rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
              <span>没有匹配的模型</span>
              <button
                type="button"
                onClick={() => setModelQuery('')}
                className="v2-focus cursor-pointer rounded-full border border-line bg-surface px-3 py-1 text-[12px] font-medium text-ink hover:bg-hover"
              >
                清空搜索
              </button>
            </div>
          ) : (
            groupedModels.map((group) => (
              <div key={group.group} className="flex flex-col gap-0.5">
                <div className="px-2 pt-1.5 pb-0.5 text-[11px] font-medium text-ink-3">
                  {group.group}
                </div>
                {group.items.map((m) => {
                  const selected = m.id === activeModel.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      data-model-option={m.id}
                      aria-pressed={selected}
                      onClick={() => handleSelectModel(m)}
                      className={cn(
                        'v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center justify-between gap-2 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                        selected
                          ? 'border-line-strong bg-page'
                          : 'border-transparent bg-transparent hover:bg-hover',
                      )}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                          <span className="truncate">{m.name}</span>
                          {m.tag ? <Badge tone="neutral">{m.tag}</Badge> : null}
                        </span>
                        <span className="mt-0.5 flex items-center gap-1.5 font-mono text-[11.5px] text-ink-3">
                          <span className="truncate">{m.id}</span>
                          <span
                            className="inline-flex shrink-0 items-center gap-[3px]"
                            title={`支持 ${m.supportedLevels} 档思考强度`}
                            aria-label={`支持 ${m.supportedLevels} 档思考强度`}
                          >
                            {CAPABILITY_DOT_VARS.slice(0, m.supportedLevels).map((dotVar) => (
                              <span
                                key={dotVar}
                                style={{ backgroundColor: `var(${dotVar})` }}
                                className="inline-block size-[5px] rounded-full"
                              />
                            ))}
                          </span>
                        </span>
                      </span>
                      {selected ? <Check className="size-4 shrink-0 text-brand-ink" /> : null}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        {syncModeNotice}
      </div>
    );

  // ── 两个底部胶囊按钮元素（桌面接 PopoverTrigger，手机接 DrawerTrigger） ─────────

  const harnessTriggerButton = (
    <button
      type="button"
      data-composer-harness-btn="true"
      data-open={openPop === 'harness' ? 'true' : 'false'}
      aria-label={`切换 Harness，当前 ${activeHarness.name}`}
      title={`${activeHarness.name} · ${activeHarness.gatewaySummary}`}
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide"
    >
      <span
        style={{ backgroundColor: `var(${activeHarness.badgeVar})` }}
        className="v2-comp-harness-badge"
        aria-hidden="true"
      >
        {activeHarness.icon}
      </span>
      <span className="v2-comp-harness-name">{activeHarness.name}</span>
      {activeHarness.availability === 'degraded' || activeHarness.availability === 'offline' ? (
        <span
          className={cn('size-1.5 rounded-full', statusDotClass(activeHarness.availability))}
          aria-hidden="true"
        />
      ) : null}
      <ChevronDown className="size-3 shrink-0 text-ink-3" aria-hidden="true" />
    </button>
  );

  const modelTriggerButton = (
    <button
      type="button"
      data-composer-model-btn="true"
      data-open={openPop === 'model' ? 'true' : 'false'}
      data-effort-level={activeEffort.key}
      data-fast-active={fastMode ? 'true' : 'false'}
      aria-label={`模型与思考强度，当前 ${activeModel.name}，${activeEffort.label}`}
      title={`${activeModel.name}（${activeModel.id}）· 思考强度：${activeEffort.label}`}
      className="v2-comp-pill v2-focus v2-hit v2-comp-mob-hide min-w-0 shrink"
    >
      <span className="v2-comp-model-name">{activeModel.name}</span>
      {fastMode ? (
        <Zap
          className="size-3 shrink-0 fill-current text-warn"
          aria-label="极速模式已开"
        />
      ) : null}
      <span className="v2-eff-tag" data-effort={activeEffort.key}>
        <span className="v2-eff-tag-dot" aria-hidden="true" />
        <span>{activeEffort.label}</span>
      </span>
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

      {/* 运行态顶部轻量提示条 */}
      {actionState.showRunStrip ? (
        <div data-composer-run-strip="true" className="v2-comp-run-strip">
          <span className="flex min-w-0 items-center gap-2">
            <span className="size-2 shrink-0 rounded-full bg-brand" aria-hidden="true" />
            <span className="truncate">{runStripText}</span>
          </span>
          {!isMobile && canStop ? (
            <button
              type="button"
              disabled={actionState.stopDisabled}
              onClick={() => void onStop()}
              className="v2-focus inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-full border-0 bg-transparent px-2 py-0.5 text-[12px] font-semibold text-inherit hover:bg-hover disabled:opacity-40"
            >
              <Square className="size-2.5 fill-current" />
              <span>停止</span>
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
        onClick={() => {
          if (isMobileCollapsed) {
            setMobileExpanded(true);
            requestAnimationFrame(() => textareaRef.current?.focus());
          }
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
                title="停并重改：停掉当前轮并把刚发的话放回输入框"
                onClick={() => void handleRecallClick()}
                className="v2-comp-act v2-comp-act-circle v2-focus v2-hit"
              >
                {recalling ? (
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
                    ? '正在发送停止请求…'
                    : canStop
                      ? '停止当前任务'
                      : '等待分配任务号，暂不可停止'
                }
                onClick={() => void onStop()}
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
                onClick={() => void submitDraft('queue')}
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
            {catalog.hasLiveAccounts
              ? `账号状态已接入（${catalog.availableCount} 可用）`
              : '配置面板为本地预览'}
          </span>
        </div>
        <div className="shrink-0 font-mono text-[11px] text-ink-3">
          {hasRunning ? 'Enter 补充 · ⌘Enter 排队' : 'Enter 发送 · Shift+Enter 换行'}
        </div>
      </div>
    </div>
  );
}
