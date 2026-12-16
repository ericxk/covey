/** 全站统一的 4 级模型选择器核心（Harness → 供应商 → 模型 → 思考预算）与弹层外壳：
 *  复用 settings.css 的 .st-pick / .st-popx / .st-gr.cfg > .st-cell，供插件模型绑定、备用优先级与设置弹层共用，
 *  保证视觉、字段命名（始终叫 Harness / 供应商 / 模型 / 思考预算）、单供应商展示与焦点态完全一致。 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type {
  ModelCatalogEffort,
  ModelCatalogHarness,
  ModelCatalogModel,
  ModelCatalogProvider,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from './m/Sheet';
import {
  catalogEffortChoices,
  formatCatalogSummaryParts,
  pickCatalogHarness,
  pickCatalogModel,
  pickCatalogProvider,
  resolveCatalogSelection,
  type CatalogSelection,
} from './modelCatalog';
import { formatModelName } from './modelName';
import './settings.css';

interface FieldOption {
  value: string;
  label: string;
}

const DEFAULT_EFFORT_VALUE = '__default__';

const FieldRow: React.FC<{
  label: string;
  value: string;
  options: readonly FieldOption[];
  disabled?: boolean;
  wide?: boolean;
  testId?: string;
  onChange: (value: string) => void;
}> = ({ label, value, options, disabled, wide, testId, onChange }) => {
  const single: boolean = options.length <= 1;
  const shownText: string = options.find((o) => o.value === value)?.label ?? (options[0]?.label || value);
  return (
    <div className={`st-cell${wide ? ' wd' : ''}`}>
      <div className="st-l">{label}</div>
      <div className="st-c">
        {single ? (
          <span className="st-one" title={shownText} data-testid={testId}>{shownText}</span>
        ) : (
          <select
            className="st-sel"
            value={value}
            disabled={disabled}
            aria-label={label}
            title={shownText}
            data-testid={testId}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
          >
            {options.some((o) => o.value === value) ? null : <option value={value}>{value}</option>}
            {options.map((o) => (
              <option key={o.value || '__empty__'} value={o.value} title={o.label}>{o.label}</option>
            ))}
          </select>
        )}
      </div>
    </div>
  );
};

export interface ModelFieldsProps {
  catalog: readonly ModelCatalogHarness[];
  value: Partial<CatalogSelection>;
  onChange: (next: CatalogSelection) => void;
  allowEmpty?: boolean;
  emptyLabel?: string;
  allowDefaultEffort?: boolean;
  defaultEffortLabel?: string;
  hideEffort?: boolean;
  disabled?: boolean;
  testIdPrefix?: string;
  extraRows?: React.ReactNode;
}

/** 统一 4 级联动字段组：Harness → 供应商 → 模型 → 思考预算 */
export const ModelFields: React.FC<ModelFieldsProps> = ({
  catalog,
  value,
  onChange,
  allowEmpty = false,
  emptyLabel = '跟随默认模型',
  allowDefaultEffort = false,
  defaultEffortLabel = '模型默认',
  hideEffort = false,
  disabled = false,
  testIdPrefix,
  extraRows,
}) => {
  const resolved: CatalogSelection = useMemo(
    () => resolveCatalogSelection(catalog, value, { allowEmpty, allowDefaultEffort }),
    [catalog, value, allowEmpty, allowDefaultEffort],
  );

  const selHarness: ModelCatalogHarness | undefined = catalog.find((h) => h.harness === resolved.harness);
  const providers: readonly ModelCatalogProvider[] = selHarness?.providers ?? [];
  const selProvider: ModelCatalogProvider | undefined =
    providers.find((p) => p.id === resolved.provider) ?? providers[0];
  const models: readonly ModelCatalogModel[] = selProvider?.models ?? [];
  const selModel: ModelCatalogModel | undefined = models.find((m) => m.id === resolved.model);
  const efforts: readonly ModelCatalogEffort[] = catalogEffortChoices(selModel, allowDefaultEffort);

  const harnessOptions: FieldOption[] = useMemo(() => {
    const out: FieldOption[] = [];
    if (allowEmpty) out.push({ value: '', label: emptyLabel });
    for (const h of catalog) {
      out.push({ value: h.harness, label: h.label || h.harness });
    }
    if (resolved.harness && !out.some((o) => o.value === resolved.harness)) {
      out.push({ value: resolved.harness, label: `${resolved.harness}（当前未启用）` });
    }
    return out;
  }, [catalog, allowEmpty, emptyLabel, resolved.harness]);

  const providerOptions: FieldOption[] = useMemo(() => {
    const out: FieldOption[] = providers.map((p) => ({ value: p.id, label: p.label || p.id || '自带' }));
    if (resolved.provider && !out.some((o) => o.value === resolved.provider)) {
      out.push({ value: resolved.provider, label: resolved.provider });
    }
    return out;
  }, [providers, resolved.provider]);

  const modelOptions: FieldOption[] = useMemo(() => {
    const out: FieldOption[] = models.map((m) => ({ value: m.id, label: formatModelName(m.label || m.id) || m.id }));
    if (resolved.model && !out.some((o) => o.value === resolved.model)) {
      out.push({ value: resolved.model, label: `${formatModelName(resolved.model) || resolved.model}（不在目录）` });
    }
    return out;
  }, [models, resolved.model]);

  const effortOptions: FieldOption[] = useMemo(() => {
    const out: FieldOption[] = [];
    if (allowDefaultEffort) {
      out.push({ value: DEFAULT_EFFORT_VALUE, label: defaultEffortLabel });
    }
    for (const ef of efforts) {
      out.push({ value: ef.value, label: ef.label || ef.value });
    }
    if (resolved.effort && !out.some((o) => o.value === resolved.effort)) {
      out.push({ value: resolved.effort, label: resolved.effort });
    }
    return out;
  }, [efforts, allowDefaultEffort, defaultEffortLabel, resolved.effort]);

  const showDetails: boolean = Boolean(resolved.harness);
  const showEffort: boolean = !hideEffort && showDetails && (allowDefaultEffort ? effortOptions.length > 1 : effortOptions.length > 0);
  const effortValue: string = allowDefaultEffort
    ? (resolved.effort || DEFAULT_EFFORT_VALUE)
    : (resolved.effort || effortOptions[0]?.value || '');

  const tid = (suffix: string): string | undefined => (testIdPrefix ? `${testIdPrefix}-${suffix}` : undefined);

  return (
    <div className="st-list">
      <div className="st-gr cfg n4">
        <FieldRow
          label="Harness"
          value={resolved.harness}
          options={harnessOptions}
          disabled={disabled}
          testId={tid('harness')}
          onChange={(nextHarness: string) =>
            onChange(pickCatalogHarness(catalog, resolved, nextHarness, { allowEmpty, allowDefaultEffort }))
          }
        />
        {showDetails ? (
          <>
            {providerOptions.length > 0 ? (
              <FieldRow
                label="供应商"
                value={selProvider?.id ?? resolved.provider}
                options={providerOptions}
                disabled={disabled}
                testId={tid('provider')}
                onChange={(nextProvider: string) =>
                  onChange(pickCatalogProvider(catalog, resolved, nextProvider, { allowEmpty, allowDefaultEffort }))
                }
              />
            ) : null}
            <FieldRow
              label="模型"
              value={resolved.model}
              options={modelOptions}
              disabled={disabled}
              wide
              testId={tid('model')}
              onChange={(nextModel: string) =>
                onChange(pickCatalogModel(catalog, resolved, nextModel, { allowEmpty, allowDefaultEffort }))
              }
            />
            {showEffort ? (
              <FieldRow
                label="思考预算"
                value={effortValue}
                options={effortOptions}
                disabled={disabled}
                testId={tid('effort')}
                onChange={(nextEffort: string) =>
                  onChange({
                    ...resolved,
                    effort: allowDefaultEffort && nextEffort === DEFAULT_EFFORT_VALUE ? '' : nextEffort,
                  })
                }
              />
            ) : null}
          </>
        ) : null}
        {extraRows}
      </div>
    </div>
  );
};

export interface CatalogModelPickerProps {
  title: string;
  catalog: readonly ModelCatalogHarness[];
  value: Partial<CatalogSelection>;
  onChange: (next: CatalogSelection) => void;
  allowEmpty?: boolean;
  emptyLabel?: string;
  allowDefaultEffort?: boolean;
  hideEffort?: boolean;
  disabled?: boolean;
  hasErr?: boolean;
  triggerTestId?: string;
  popoverTestId?: string;
  fieldTestIdPrefix?: string;
  footer?: React.ReactNode;
}

/** 统一弹层型模型选择器：外观、宽度（440px）、触发按钮和手机 Sheet 与设置页 ModelPicker 完全一致 */
export const CatalogModelPicker: React.FC<CatalogModelPickerProps> = ({
  title,
  catalog,
  value,
  onChange,
  allowEmpty = false,
  emptyLabel = '跟随默认模型',
  allowDefaultEffort = false,
  hideEffort = false,
  disabled = false,
  hasErr = false,
  triggerTestId,
  popoverTestId = 'model-picker-pop',
  fieldTestIdPrefix,
  footer,
}) => {
  const desktop: boolean = useIsDesktop();
  const [open, setOpen] = useState<boolean>(false);
  const close = useCallback(() => setOpen(false), []);

  const resolved: CatalogSelection = useMemo(
    () => resolveCatalogSelection(catalog, value, { allowEmpty, allowDefaultEffort }),
    [catalog, value, allowEmpty, allowDefaultEffort],
  );
  const [draft, setDraft] = useState<CatalogSelection>(resolved);

  useEffect(() => {
    setDraft(resolved);
  }, [resolved]);

  const { head, rest } = useMemo(
    () => formatCatalogSummaryParts(catalog, value, { emptyLabel, includeEffort: !hideEffort }),
    [catalog, value, emptyLabel, hideEffort],
  );
  const triggerLabel: string = `${title}：${[head, ...rest].join('，')}`;
  const triggerContent = (
    <>
      <b>{head}</b>
      {rest.map((t: string, i: number) => (
        <span key={`${i}-${t}`} className="st-pick-r"><i>·</i>{t}</span>
      ))}
    </>
  );

  const handleFieldChange = (next: CatalogSelection): void => {
    setDraft(next);
    onChange(next);
  };

  const fields = (
    <>
      <ModelFields
        catalog={catalog}
        value={draft}
        onChange={handleFieldChange}
        allowEmpty={allowEmpty}
        emptyLabel={emptyLabel}
        allowDefaultEffort={allowDefaultEffort}
        hideEffort={hideEffort}
        disabled={disabled}
        testIdPrefix={fieldTestIdPrefix}
      />
      {footer}
    </>
  );

  if (desktop) {
    return (
      <div className="st-pickw">
        <RouteCloseGuard open={open} onClose={close} />
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger
            render={
              <button
                type="button"
                className={`st-pick${open ? ' on' : ''}${hasErr ? ' err' : ''}`}
                aria-label={triggerLabel}
                disabled={disabled}
                data-testid={triggerTestId}
              >
                {triggerContent}
              </button>
            }
          />
          <PopoverContent
            side="bottom"
            align="end"
            sideOffset={8}
            aria-label={title}
            data-testid={popoverTestId}
            className="st-popx"
          >
            <div className="st-popx-h">{title}</div>
            {fields}
          </PopoverContent>
        </Popover>
      </div>
    );
  }

  return (
    <div className="st-pickw">
      <button
        type="button"
        className={`st-pick${open ? ' on' : ''}${hasErr ? ' err' : ''}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={triggerLabel}
        disabled={disabled}
        data-testid={triggerTestId}
        onClick={() => setOpen((v) => !v)}
      >
        {triggerContent}
      </button>
      <Sheet open={open} onClose={close} title={title} className="st-pick-sheet">
        <div className="st-popx-sheet" data-testid={popoverTestId}>
          {fields}
        </div>
      </Sheet>
    </div>
  );
};
