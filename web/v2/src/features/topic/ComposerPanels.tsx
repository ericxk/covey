/**
 * 聊天框弹层/贴底抽屉共用面板组件（桌面 Popover 与手机 Drawer 复用同一套视图）：
 * - 共用搜索输入、空结果、图标块与切换说明，消除重复代码；
 * - 去掉无实效的「设为默认 / 固定模型 / 假转圈刷新」按钮；
 * - 模型列表仅列本话题真实运行过的模型，并给出直达旧页面切换入口。
 */
import * as React from 'react';
import {
  Check,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Info,
  Search,
  Zap,
} from 'lucide-react';
import { Badge, cn } from '@v2/ui';
import {
  availabilityLabel,
  EFFORT_LEVELS,
  getEffortSpec,
  type ComposerCatalogState,
  type ComposerHarnessOption,
  type ComposerModelOption,
  type GroupedModels,
} from './composerLogic';

export function statusDotClass(availability: ComposerHarnessOption['availability']): string {
  if (availability === 'available') return 'bg-ok';
  if (availability === 'degraded') return 'bg-warn';
  if (availability === 'offline') return 'bg-err';
  return 'bg-line-strong';
}

function HarnessIconBox({
  icon,
  badgeVar,
  isDefault,
}: {
  icon: string;
  badgeVar?: string;
  isDefault?: boolean;
}): React.ReactElement {
  return (
    <span
      style={!isDefault && badgeVar ? { backgroundColor: `var(${badgeVar})` } : undefined}
      className={cn(
        'inline-flex size-7.5 shrink-0 items-center justify-center rounded-[9px] text-[12.5px] font-semibold',
        isDefault
          ? 'border border-line-strong bg-inset text-ink-2'
          : 'text-brand-fg',
      )}
      aria-hidden="true"
    >
      {icon}
    </span>
  );
}

function ComposerSearchInput({
  value,
  onChange,
  placeholder,
  dataAttr,
  onCompositionStart,
  onCompositionEnd,
}: {
  value: string;
  onChange: (next: string) => void;
  placeholder: string;
  dataAttr: 'harness' | 'model';
  onCompositionStart: () => void;
  onCompositionEnd: () => void;
}): React.ReactElement {
  return (
    <div className="relative">
      <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-ink-3" />
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onCompositionStart={onCompositionStart}
        onCompositionEnd={onCompositionEnd}
        data-harness-search={dataAttr === 'harness' ? 'true' : undefined}
        data-model-search={dataAttr === 'model' ? 'true' : undefined}
        placeholder={placeholder}
        className="v2-focus h-8.5 w-full rounded-full border border-line bg-field pr-3 pl-8.5 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-10 pointer-coarse:text-[16px]"
      />
    </div>
  );
}

function ComposerEmptySearch({
  label,
  onClear,
}: {
  label: string;
  onClear: () => void;
}): React.ReactElement {
  return (
    <div className="flex flex-col items-center gap-2 rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
      <span>{label}</span>
      <button
        type="button"
        onClick={onClear}
        className="v2-focus cursor-pointer rounded-full border border-line bg-surface px-3 py-1 text-[12px] font-medium text-ink hover:bg-hover"
      >
        清空搜索
      </button>
    </div>
  );
}

function ComposerPreviewNotice({ oldPageUrl }: { oldPageUrl?: string | null }): React.ReactElement {
  return (
    <div
      data-composer-sync-notice="local_preview"
      className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page px-2.5 py-1.5 text-[11.5px] text-ink-3"
    >
      <span className="inline-flex min-w-0 items-center gap-1.5">
        <Info className="size-3.5 shrink-0 text-ink-3" />
        <span>这里还不能切换，请到旧页面改</span>
      </span>
      {oldPageUrl ? (
        <a
          href={oldPageUrl}
          target="_blank"
          rel="noreferrer"
          className="v2-focus inline-flex shrink-0 items-center gap-0.5 font-medium text-brand-ink no-underline hover:underline"
        >
          <span>去旧页面</span>
          <ExternalLink className="size-3" />
        </a>
      ) : null}
    </div>
  );
}

export interface ComposerHarnessPanelProps {
  catalog: ComposerCatalogState;
  filteredHarnesses: readonly ComposerHarnessOption[];
  previewHarnessId: string | null;
  query: string;
  oldPageUrl?: string | null;
  onQueryChange: (next: string) => void;
  onSelectHarness: (harness: ComposerHarnessOption) => void;
  onResetPreview: () => void;
  onCompositionStart: () => void;
  onCompositionEnd: () => void;
}

export function ComposerHarnessPanel({
  catalog,
  filteredHarnesses,
  previewHarnessId,
  query,
  oldPageUrl,
  onQueryChange,
  onSelectHarness,
  onResetPreview,
  onCompositionStart,
  onCompositionEnd,
}: ComposerHarnessPanelProps): React.ReactElement {
  return (
    <div data-composer-panel="harness" className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-2 px-1">
        <span className="text-[13.5px] font-semibold text-ink">Harness</span>
        {catalog.hasLiveAccounts ? (
          <Badge tone={catalog.availableCount > 0 ? 'ok' : 'warn'}>
            <span
              className={cn(
                'size-1.5 rounded-full',
                catalog.availableCount > 0 ? 'bg-ok' : 'bg-warn',
              )}
              aria-hidden="true"
            />
            <span>{catalog.availableCount} 个可用</span>
          </Badge>
        ) : (
          <Badge tone="neutral">
            <span>未连实时账号</span>
          </Badge>
        )}
      </div>

      <ComposerSearchInput
        value={query}
        onChange={onQueryChange}
        placeholder="搜索 Harness 或供应商…"
        dataAttr="harness"
        onCompositionStart={onCompositionStart}
        onCompositionEnd={onCompositionEnd}
      />

      <div className="flex max-h-[240px] flex-col gap-1 overflow-y-auto">
        {filteredHarnesses.length === 0 ? (
          <ComposerEmptySearch label="没有匹配的 Harness" onClear={() => onQueryChange('')} />
        ) : (
          filteredHarnesses.map((h) => {
            const selected = h.id === previewHarnessId;
            return (
              <button
                key={h.id}
                type="button"
                data-harness-option={h.id}
                aria-pressed={selected}
                onClick={() => onSelectHarness(h)}
                className={cn(
                  'v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                  selected
                    ? 'border-line-strong bg-page'
                    : 'border-transparent bg-transparent hover:bg-hover',
                )}
              >
                <HarnessIconBox icon={h.icon} badgeVar={h.badgeVar} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
                    <span className="truncate">{h.name}</span>
                    {selected ? <Badge tone="warn">预览</Badge> : null}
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
                    aria-label={availabilityLabel(h.availability)}
                    title={availabilityLabel(h.availability)}
                  />
                )}
              </button>
            );
          })
        )}
      </div>

      {previewHarnessId || oldPageUrl ? (
        <div className="flex flex-col gap-0.5 border-t border-line pt-2">
          {previewHarnessId ? (
            <button
              type="button"
              data-composer-reset-harness="true"
              onClick={onResetPreview}
              className="v2-focus flex w-full cursor-pointer items-center justify-between gap-2 rounded-[10px] border-0 bg-transparent px-2 py-1.5 text-left text-[12.5px] text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
            >
              <span>恢复默认显示</span>
              <span className="text-[11.5px] text-ink-3">清除本页预览</span>
            </button>
          ) : null}

          {oldPageUrl ? (
            <a
              href={oldPageUrl}
              target="_blank"
              rel="noreferrer"
              className="v2-focus flex w-full items-center justify-between gap-2 rounded-[10px] px-2 py-1.5 text-[12.5px] text-ink-2 no-underline hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
            >
              <span>去旧页面切换与查看账号</span>
              <ChevronRight className="size-3.5 text-ink-3" />
            </a>
          ) : null}
        </div>
      ) : null}

      <ComposerPreviewNotice oldPageUrl={oldPageUrl} />
    </div>
  );
}

export interface ComposerModelPanelProps {
  view: 'effort' | 'list';
  previewHarness: ComposerHarnessOption | null;
  displayModel: ComposerModelOption | null;
  observedModels: readonly ComposerModelOption[];
  groupedModels: readonly GroupedModels[];
  filteredModelCount: number;
  previewEffortIdx: number | null;
  fastMode: boolean;
  hasModelPreview: boolean;
  query: string;
  oldPageUrl?: string | null;
  onViewChange: (view: 'effort' | 'list') => void;
  onQueryChange: (next: string) => void;
  onSelectModel: (model: ComposerModelOption) => void;
  onSelectEffort: (idx: number) => void;
  onToggleFast: () => void;
  onResetPreview: () => void;
  onCompositionStart: () => void;
  onCompositionEnd: () => void;
}

export function ComposerModelPanel({
  view,
  previewHarness,
  displayModel,
  observedModels,
  groupedModels,
  filteredModelCount,
  previewEffortIdx,
  fastMode,
  hasModelPreview,
  query,
  oldPageUrl,
  onViewChange,
  onQueryChange,
  onSelectModel,
  onSelectEffort,
  onToggleFast,
  onResetPreview,
  onCompositionStart,
  onCompositionEnd,
}: ComposerModelPanelProps): React.ReactElement {
  const activeEffort = previewEffortIdx !== null ? getEffortSpec(previewEffortIdx) : null;

  if (view === 'list') {
    return (
      <div data-composer-panel="model-list" className="flex flex-col gap-2.5">
        <div className="flex items-center justify-between gap-2 px-0.5">
          <button
            type="button"
            data-back-to-effort="true"
            onClick={() => onViewChange('effort')}
            className="v2-focus inline-flex cursor-pointer items-center gap-1 rounded-[8px] border-0 bg-transparent px-1 py-1 text-[13.5px] font-semibold text-ink hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
          >
            <ChevronLeft className="size-4" />
            <span>选择模型</span>
          </button>

          <Badge tone="neutral">本话题已运行 · {filteredModelCount} 个</Badge>
        </div>

        {observedModels.length > 0 ? (
          <ComposerSearchInput
            value={query}
            onChange={onQueryChange}
            placeholder="搜索本话题运行过的模型…"
            dataAttr="model"
            onCompositionStart={onCompositionStart}
            onCompositionEnd={onCompositionEnd}
          />
        ) : null}

        <div className="flex max-h-[260px] flex-col gap-1 overflow-y-auto">
          {observedModels.length === 0 ? (
            <div className="flex flex-col items-center gap-2 rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
              <span>本话题还没有记录到运行过的模型，当前沿用默认配置</span>
              {oldPageUrl ? (
                <a
                  href={oldPageUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="v2-focus inline-flex items-center gap-1 rounded-full border border-line bg-surface px-3 py-1 text-[12px] font-medium text-brand-ink no-underline hover:bg-hover"
                >
                  <span>去旧页面切换</span>
                  <ExternalLink className="size-3" />
                </a>
              ) : null}
            </div>
          ) : groupedModels.length === 0 ? (
            <ComposerEmptySearch label="没有匹配的模型" onClear={() => onQueryChange('')} />
          ) : (
            groupedModels.map((group) => (
              <div key={group.group} className="flex flex-col gap-0.5">
                <div className="px-2 pt-1.5 pb-0.5 text-[11px] font-medium text-ink-3">
                  {group.group}
                </div>
                {group.items.map((m) => {
                  const selected = displayModel?.id === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      data-model-option={m.id}
                      aria-pressed={selected}
                      onClick={() => onSelectModel(m)}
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
                        <span className="mt-0.5 block truncate font-mono text-[11.5px] text-ink-3">
                          {m.id}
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

        {oldPageUrl && observedModels.length > 0 ? (
          <a
            href={oldPageUrl}
            target="_blank"
            rel="noreferrer"
            className="v2-focus flex w-full items-center justify-between gap-2 rounded-[10px] border-t border-line px-2 pt-2.5 pb-1 text-[12.5px] text-ink-2 no-underline hover:text-ink pointer-coarse:min-h-(--v2-hit)"
          >
            <span>去旧页面切换其他模型</span>
            <ExternalLink className="size-3.5 text-ink-3" />
          </a>
        ) : null}

        <ComposerPreviewNotice oldPageUrl={oldPageUrl} />
      </div>
    );
  }

  return (
    <div data-composer-panel="model-effort" className="flex flex-col gap-3">
      {/* 顶卡：当前观测模型信息 + 原地翻页进入 ‹ 选择模型 + 极速预览开关 */}
      <div className="flex items-center gap-2.5 rounded-[14px] border border-line bg-page p-2.5">
        <HarnessIconBox
          icon={previewHarness ? previewHarness.icon : 'M'}
          badgeVar={previewHarness?.badgeVar}
          isDefault={!previewHarness}
        />

        <button
          type="button"
          data-open-model-list="true"
          onClick={() => {
            onQueryChange('');
            onViewChange('list');
          }}
          className="v2-focus group min-w-0 flex-1 cursor-pointer border-0 bg-transparent p-0 text-left"
        >
          <div className="flex items-center gap-1 text-[13.5px] font-semibold text-ink group-hover:underline">
            <span className="truncate">{displayModel ? displayModel.name : '沿用当前配置'}</span>
            <ChevronRight className="size-3.5 shrink-0 text-ink-3" />
          </div>
          <div className="truncate text-[11.5px] text-ink-3">
            {observedModels.length > 0
              ? `本话题已运行 ${observedModels.length} 个模型 · 查看`
              : '暂未读取到模型 · 去旧页面切换'}
          </div>
        </button>

        <button
          type="button"
          aria-label="极速模式预览"
          aria-pressed={fastMode}
          data-composer-fast-toggle="true"
          title={fastMode ? '关闭极速预览标记' : '开启极速预览标记（仅本页预览）'}
          onClick={onToggleFast}
          className={cn(
            'v2-focus v2-hit inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full border transition-colors',
            fastMode
              ? 'border-warn-line bg-warn-tint text-warn-ink'
              : 'border-transparent bg-transparent text-ink-3 hover:bg-hover hover:text-ink',
          )}
        >
          <Zap className={cn('size-4', fastMode && 'fill-current')} />
        </button>
      </div>

      {/* 5 档温感思考强度滑块：未读取到真实档位时不假亮默认档，点选后标明本页预览 */}
      <div className="flex flex-col gap-2 px-1">
        <div className="flex items-center justify-between gap-2 text-[12.5px]">
          <span className="inline-flex items-center gap-1.5 font-semibold text-ink">
            <span>思考强度</span>
            {activeEffort ? (
              <span
                className="v2-eff-tag"
                data-effort={activeEffort.key}
                data-effort-pop-tag="true"
              >
                <span className="v2-eff-tag-dot" aria-hidden="true" />
                <span>{activeEffort.label}</span>
              </span>
            ) : null}
          </span>
          <span className="text-[11.5px] text-ink-3">
            {activeEffort ? '本页预览' : '未读取到当前档位'}
          </span>
        </div>

        <div
          role="radiogroup"
          aria-label="思考强度预览档位"
          data-effort-slider="true"
          data-effort={activeEffort?.key ?? 'unset'}
          onKeyDown={(e) => {
            if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
              e.preventDefault();
              const next = previewEffortIdx === null ? 0 : Math.min(EFFORT_LEVELS.length - 1, previewEffortIdx + 1);
              onSelectEffort(next);
            } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
              e.preventDefault();
              const next = previewEffortIdx === null ? 0 : Math.max(0, previewEffortIdx - 1);
              onSelectEffort(next);
            }
          }}
          className="v2-eff-track"
        >
          <div
            className="v2-eff-fill"
            style={{ width: activeEffort ? `calc(${activeEffort.pct}% - 3px)` : '0px' }}
            aria-hidden="true"
          />
          {EFFORT_LEVELS.map((spec) => {
            const isCurrent = previewEffortIdx === spec.index;
            const state = isCurrent
              ? 'current'
              : previewEffortIdx !== null && spec.index < previewEffortIdx
                ? 'active'
                : 'inactive';
            return (
              <button
                key={spec.key}
                type="button"
                role="radio"
                aria-checked={isCurrent}
                aria-label={spec.label}
                data-effort-stop={spec.key}
                data-state={state}
                onClick={() => onSelectEffort(spec.index)}
                className="v2-eff-stop v2-focus"
              >
                <span className="v2-eff-stop-dot" aria-hidden="true" />
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-5 text-center text-[11.5px] text-ink-3">
          {EFFORT_LEVELS.map((spec) => {
            const isCurrent = previewEffortIdx === spec.index;
            return (
              <span key={spec.key} className={cn(isCurrent && 'font-semibold text-ink')}>
                {spec.label}
              </span>
            );
          })}
        </div>

        <p className="m-0 pt-0.5 text-[11.5px] leading-snug text-ink-3">
          {activeEffort
            ? activeEffort.hint
            : '当前轮次记录不含思考强度字段，点上方档位仅作本页预览'}
        </p>

        {hasModelPreview ? (
          <button
            type="button"
            data-composer-reset-model="true"
            onClick={onResetPreview}
            className="v2-focus self-start cursor-pointer rounded-full border border-line bg-surface px-2.5 py-1 text-[11.5px] font-medium text-ink-2 hover:bg-hover hover:text-ink"
          >
            恢复真实显示
          </button>
        ) : null}
      </div>

      <ComposerPreviewNotice oldPageUrl={oldPageUrl} />
    </div>
  );
}
