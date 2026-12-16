/**
 * 插件设置通用控件（暖石单列 760px 体系，零品牌词）：
 * - ConfirmOffSwitch：开启直切，关闭原地展开两步确认；
 * - PluginModelBindingPicker：4 级联动模型选择器（Harness → 供应商 → 模型 → 思考预算，守 U5 无模糊推荐项）；
 * - PluginRemoteList：远程搜索 + 可选批量项 + 白名单列表（暂停/恢复/原地确认移除）。
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Plus, Search } from 'lucide-react';
import type {
  ModelCatalogHarness,
  PluginConfirmOffMeta,
  PluginModelBinding,
  PluginRemoteListAddOption,
  PluginRemoteListCandidate,
  PluginRemoteListItem,
} from '@shared/api.interface';
import { Switch } from '@/components/ui/input';
import { Confirm } from '../settingsOps';
import { CatalogModelPicker } from '../ModelFields';
import type { CatalogSelection } from '../modelCatalog';
import { normalizeModelBinding } from '../plugins';

/* ---------- 1. confirm_off 二次确认开关 ---------- */

export const ConfirmOffSwitch: React.FC<{
  label: string;
  description?: string;
  checked: boolean;
  confirmOff?: PluginConfirmOffMeta;
  disabled?: boolean;
  busy?: boolean;
  error?: string;
  testId?: string;
  onChange: (next: boolean) => void | Promise<void>;
}> = ({
  label,
  description,
  checked,
  confirmOff,
  disabled,
  busy,
  error,
  testId,
  onChange,
}) => {
  const [asking, setAsking] = useState<boolean>(false);

  useEffect(() => {
    if (!checked) setAsking(false);
  }, [checked]);

  const handleToggle = (): void => {
    if (disabled || busy) return;
    if (!checked) {
      void onChange(true);
      return;
    }
    if (confirmOff?.text) {
      setAsking(true);
      return;
    }
    void onChange(false);
  };

  return (
    <div className="st-item plg-item-inline" data-testid={testId}>
      <div className="st-item-t">
        <div className="st-item-l">{label}</div>
        {description ? <div className="st-item-d">{description}</div> : null}
        {error ? <div className="plg-field-err">{error}</div> : null}
        {asking && confirmOff ? (
          <div className="plg-confirm-wrap" data-testid={testId ? `${testId}-confirm` : 'confirm-off-row'}>
            <Confirm
              text={confirmOff.text}
              ok={confirmOff.confirm_label || '确认关闭'}
              busy={Boolean(busy)}
              onOk={() => {
                setAsking(false);
                void onChange(false);
              }}
              onNo={() => setAsking(false)}
            />
          </div>
        ) : null}
      </div>
      <Switch
        checked={checked}
        aria-label={label}
        disabled={Boolean(disabled || busy)}
        onCheckedChange={handleToggle}
      />
    </div>
  );
};

/* ---------- 2. 4 级模型选择器（format: "model_binding" / "model"，与设置页 ModelPicker 共享 CatalogModelPicker） ---------- */

export const PluginModelBindingPicker: React.FC<{
  title: string;
  value: unknown;
  outputType?: 'object' | 'string';
  catalog: readonly ModelCatalogHarness[];
  fallbackOptions?: ReadonlyArray<{ value: string; label: string }>;
  disabled?: boolean;
  hasErr?: boolean;
  testId?: string;
  onChange: (next: PluginModelBinding | string) => void;
}> = ({
  title,
  value,
  outputType = 'object',
  catalog,
  fallbackOptions,
  disabled,
  hasErr,
  testId,
  onChange,
}) => {
  const curBinding = useMemo(() => normalizeModelBinding(value), [value]);

  // 旧 Bridge 尚未推送 model_catalog 时优雅降级为扁平下拉
  if (!catalog.length) {
    const strVal: string = typeof value === 'string'
      ? value
      : curBinding.harness && curBinding.model
        ? `${curBinding.harness}:${curBinding.model}`
        : '';
    const opts = fallbackOptions ?? [{ value: '', label: '跟随默认模型' }];
    return (
      <select
        className={`plg-select${hasErr ? ' err' : ''}`}
        value={strVal}
        disabled={disabled}
        aria-label={title}
        data-testid={testId}
        onChange={(e: React.ChangeEvent<HTMLSelectElement>) => {
          const v = e.target.value;
          if (outputType === 'string') onChange(v);
          else onChange(normalizeModelBinding(v));
        }}
      >
        {opts.map((m) => <option key={m.value || '__default__'} value={m.value}>{m.label}</option>)}
        {strVal && !opts.some((o) => o.value === strVal) ? <option value={strVal}>{strVal}</option> : null}
      </select>
    );
  }

  const emit = (next: Partial<CatalogSelection>): void => {
    if (outputType === 'string') {
      if (!next.harness && !next.model) {
        onChange('');
        return;
      }
      onChange(next.harness ? `${next.harness}:${next.model || ''}` : next.model || '');
      return;
    }
    const clean: PluginModelBinding = {};
    if (next.harness) clean.harness = next.harness;
    if (next.provider) clean.provider = next.provider;
    if (next.model) clean.model = next.model;
    if (next.effort) clean.effort = next.effort;
    onChange(clean);
  };

  const hasCustom: boolean = Boolean(curBinding.harness || curBinding.model);

  return (
    <CatalogModelPicker
      title={title}
      catalog={catalog}
      value={curBinding}
      onChange={emit}
      allowEmpty
      emptyLabel="跟随默认模型"
      hideEffort={outputType === 'string'}
      disabled={disabled}
      hasErr={hasErr}
      triggerTestId={testId || 'plugin-model-binding-btn'}
      popoverTestId="plugin-model-binding-pop"
      fieldTestIdPrefix="model-binding"
      footer={hasCustom ? (
        <div className="st-popx-foot end">
          <button
            type="button"
            className="btn sm"
            disabled={disabled}
            onClick={() => emit({})}
          >
            恢复默认
          </button>
        </div>
      ) : null}
    />
  );
};

/* ---------- 3. 远程搜索白名单列表控件 ---------- */

export const PluginRemoteList: React.FC<{
  sectionId: string;
  title?: string;
  description?: string;
  searchPlaceholder?: string;
  emptyText?: string;
  addOptions?: readonly PluginRemoteListAddOption[];
  items: readonly PluginRemoteListItem[];
  disabled?: boolean;
  onSearch: (query: string, opts: Record<string, boolean>) => Promise<PluginRemoteListCandidate[]>;
  onAdd: (candidate: PluginRemoteListCandidate, opts: Record<string, boolean>) => Promise<boolean>;
  onTogglePause?: (item: PluginRemoteListItem, pause: boolean) => Promise<void>;
  onRemove?: (item: PluginRemoteListItem) => Promise<void>;
}> = ({
  sectionId,
  title,
  description,
  searchPlaceholder,
  emptyText,
  addOptions,
  items,
  disabled,
  onSearch,
  onAdd,
  onTogglePause,
  onRemove,
}) => {
  const [query, setQuery] = useState<string>('');
  const [opts, setOpts] = useState<Record<string, boolean>>(() => {
    const init: Record<string, boolean> = {};
    for (const o of addOptions ?? []) init[o.key] = Boolean(o.default);
    return init;
  });
  const [searching, setSearching] = useState<boolean>(false);
  const [searchErr, setSearchErr] = useState<string>('');
  const [candidates, setCandidates] = useState<PluginRemoteListCandidate[] | null>(null);
  const [busyId, setBusyId] = useState<string>('');
  const [confirmRemoveId, setConfirmRemoveId] = useState<string>('');

  const doSearch = async (): Promise<void> => {
    const q = query.trim();
    if (!q || searching || disabled) return;
    setSearching(true);
    setSearchErr('');
    try {
      const found = await onSearch(q, opts);
      setCandidates(found);
    } catch (err) {
      setSearchErr(err instanceof Error ? err.message : '搜索没成功，请稍后再试');
    } finally {
      setSearching(false);
    }
  };

  const handleAdd = async (cand: PluginRemoteListCandidate): Promise<void> => {
    if (disabled || busyId) return;
    setBusyId(`add:${cand.id}`);
    setSearchErr('');
    try {
      const ok = await onAdd(cand, opts);
      if (ok) {
        setCandidates((prev) => prev?.map((c) => (c.id === cand.id ? { ...c, added: true } : c)) ?? null);
      }
    } catch (err) {
      setSearchErr(err instanceof Error ? err.message : '添加没成功');
    } finally {
      setBusyId('');
    }
  };

  const handleToggle = async (item: PluginRemoteListItem): Promise<void> => {
    if (!onTogglePause || disabled || busyId) return;
    setBusyId(`pause:${item.id}`);
    try {
      await onTogglePause(item, !item.paused);
    } finally {
      setBusyId('');
    }
  };

  const handleRemove = async (item: PluginRemoteListItem): Promise<void> => {
    if (!onRemove || disabled || busyId) return;
    setBusyId(`rm:${item.id}`);
    try {
      await onRemove(item);
      setConfirmRemoveId('');
    } finally {
      setBusyId('');
    }
  };

  return (
    <section className="st-sec" data-testid={`plugin-remote-list-${sectionId}`}>
      {title ? <h3 className="st-h">{title}</h3> : null}
      {description ? <p className="st-lead">{description}</p> : null}

      <div className="st-list st-card plg-block-gap">
        <div className="st-item plg-item-stack">
          <div className="plg-rl-search-row">
            <div className="plg-rl-input-wrap">
              <Search className="plg-rl-ico" aria-hidden="true" />
              <input
                type="search"
                className="plg-rl-input"
                value={query}
                disabled={Boolean(disabled || searching)}
                placeholder={searchPlaceholder || '输入姓名、邮箱、群名或 ID 查找'}
                aria-label={title || '搜索添加'}
                data-testid={`remote-list-input-${sectionId}`}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void doSearch();
                  }
                }}
              />
            </div>
            <button
              type="button"
              className="btn sm pri"
              disabled={Boolean(disabled || searching || !query.trim())}
              data-testid={`remote-list-search-btn-${sectionId}`}
              onClick={() => void doSearch()}
            >
              {searching ? '查找中…' : '查找'}
            </button>
          </div>

          {addOptions?.length ? (
            <div className="plg-rl-opts">
              {addOptions.map((o) => (
                <label key={o.key} className="st-chk plg-rl-chk">
                  <input
                    type="checkbox"
                    checked={Boolean(opts[o.key])}
                    disabled={disabled}
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => setOpts((prev) => ({ ...prev, [o.key]: e.target.checked }))}
                  />
                  <span>{o.label}</span>
                </label>
              ))}
            </div>
          ) : null}

          {searchErr ? <div className="plg-field-err">{searchErr}</div> : null}

          {candidates !== null ? (
            <div className="plg-rl-cands" data-testid={`remote-list-candidates-${sectionId}`}>
              <div className="plg-rl-cands-hd">
                <span>查找结果（{candidates.length}）</span>
                <button type="button" className="plg-link-btn" onClick={() => setCandidates(null)}>收起</button>
              </div>
              {candidates.length ? (
                candidates.map((cand) => (
                  <div key={cand.id} className="plg-rl-cand-row" data-testid={`remote-list-cand-${cand.id}`}>
                    <div className="plg-rl-meta">
                      <div className="plg-title-inline">
                        <span className="plg-rl-name">{cand.title}</span>
                        {cand.badge ? <span className="plg-chip short">{cand.badge}</span> : null}
                      </div>
                      {cand.subtitle ? <div className="st-item-d">{cand.subtitle}</div> : null}
                    </div>
                    <button
                      type="button"
                      className={`btn sm${cand.added ? '' : ' pri'}`}
                      disabled={Boolean(disabled || cand.added || busyId === `add:${cand.id}`)}
                      data-testid={`remote-list-add-${cand.id}`}
                      onClick={() => void handleAdd(cand)}
                    >
                      {cand.added ? '已在列表' : busyId === `add:${cand.id}` ? '添加中…' : (
                        <>
                          <Plus aria-hidden="true" />
                          <span>添加</span>
                        </>
                      )}
                    </button>
                  </div>
                ))
              ) : (
                <div className="st-item-d">没有找到匹配项，换个关键词试试</div>
              )}
            </div>
          ) : null}
        </div>

        {items.length ? (
          items.map((item) => (
            <div key={item.id} className="st-item plg-item-ctrl" data-testid={`remote-list-item-${item.id}`}>
              <div className="st-item-t">
                <div className="st-item-l plg-title-inline">
                  <span>{item.title}</span>
                  {item.badge ? <span className="plg-chip short">{item.badge}</span> : null}
                  {item.paused ? <span className="plg-li-word stop">已暂停</span> : null}
                </div>
                {item.subtitle ? <div className="st-item-d">{item.subtitle}</div> : null}
                {confirmRemoveId === item.id ? (
                  <div className="plg-confirm-wrap">
                    <Confirm
                      text={item.remove_confirm || `确定把「${item.title}」移出列表吗？`}
                      ok="确认移除"
                      busy={busyId === `rm:${item.id}`}
                      onOk={() => void handleRemove(item)}
                      onNo={() => setConfirmRemoveId('')}
                    />
                  </div>
                ) : null}
              </div>
              <div className="plg-ctrl-slot">
                {item.can_pause !== false && onTogglePause ? (
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={Boolean(disabled || busyId === `pause:${item.id}`)}
                    data-testid={`remote-list-pause-${item.id}`}
                    onClick={() => void handleToggle(item)}
                  >
                    {item.paused ? '恢复' : '暂停'}
                  </button>
                ) : null}
                {item.can_remove !== false && onRemove ? (
                  <button
                    type="button"
                    className="btn sm ghost"
                    disabled={Boolean(disabled || busyId === `rm:${item.id}`)}
                    data-testid={`remote-list-remove-${item.id}`}
                    onClick={() => setConfirmRemoveId(item.id)}
                  >
                    移除
                  </button>
                ) : null}
              </div>
            </div>
          ))
        ) : (
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-d">{emptyText || '列表还是空的，用上面的搜索框添加第一项'}</div>
            </div>
          </div>
        )}
      </div>
    </section>
  );
};
