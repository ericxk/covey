/** 设置页「模型」页签的「干活话题备用池」区块：开关、安全拒答自动交接、最多 2 条备用规则增删改与当前冷却线路提示。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowRight, Pencil, Plus, Trash2 } from 'lucide-react';
import type {
  ModelCatalogHarness,
  SettingsWorkerFailover,
  WorkerFailoverRule,
} from '@shared/api.interface';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Receipt, type Ops } from '../settingsOps';
import {
  DEFAULT_MAX_RULES,
  activeRestingRoutes,
  catalogEffortsFor,
  catalogModelsFor,
  formatRuleSide,
  normalizeWorkerEffort,
  pickDefaultRuleDraft,
  validateWorkerRuleDraft,
  workerKindsOf,
  workerRuleIssue,
  workerRulesPayload,
  workerSwitchPayload,
  type CatalogModelChoice,
  type RestingRouteView,
} from '../workerFailover';
import { Item } from './parts';
import '../worker-failover.css';

const ALL_MODELS_SENTINEL = '__all__';
const DEFAULT_EFFORT_SENTINEL = '__default__';

export const WorkerFailoverCard: React.FC<{
  wf: SettingsWorkerFailover;
  catalog: readonly ModelCatalogHarness[];
  ops: Ops;
  now: number;
}> = ({ wf, catalog, ops, now }) => {
  const secRef = useRef<HTMLElement | null>(null);
  const kinds = useMemo(() => workerKindsOf(wf), [wf]);
  const maxRules: number = wf.max_rules > 0 ? wf.max_rules : DEFAULT_MAX_RULES;
  const rules: readonly WorkerFailoverRule[] = useMemo(() => (Array.isArray(wf.rules) ? wf.rules : []), [wf.rules]);

  // 乐观开关状态，等回执落盘后再回归服务端快照
  const [wantEnabled, setWantEnabled] = useState<boolean | null>(null);
  const [wantRefusal, setWantRefusal] = useState<boolean | null>(null);
  const enabledPhase = ops.st['wf_enabled']?.phase;
  const refusalPhase = ops.st['wf_refusal']?.phase;
  const rulesPhase = ops.st['wf_rules']?.phase;

  useEffect(() => {
    if (enabledPhase !== 'saving') setWantEnabled(null);
  }, [wf.enabled, enabledPhase]);

  useEffect(() => {
    if (refusalPhase !== 'saving') setWantRefusal(null);
  }, [wf.on_refusal, refusalPhase]);

  // 从设置搜索直达 #worker-failover 时定位到该区块
  useEffect(() => {
    if (typeof window !== 'undefined' && window.location.hash === '#worker-failover') {
      const reduced: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
      secRef.current?.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
    }
  }, []);

  const shownEnabled: boolean = wantEnabled ?? wf.enabled;
  const shownRefusal: boolean = wantRefusal ?? wf.on_refusal;
  const rulesBusy: boolean = rulesPhase === 'saving';

  // 规则编辑器状态：editIndex === null 表示关闭，-1 表示新增，>=0 表示编辑已有条目
  const [editIndex, setEditIndex] = useState<number | null>(null);
  const [draft, setDraft] = useState<WorkerFailoverRule | null>(null);
  const [formErr, setFormErr] = useState<string>('');
  const prevRulesPhase = useRef<string | undefined>(rulesPhase);

  useEffect(() => {
    if (prevRulesPhase.current === 'saving' && rulesPhase === 'done') {
      setEditIndex(null);
      setDraft(null);
      setFormErr('');
    }
    prevRulesPhase.current = rulesPhase;
  }, [rulesPhase]);

  const restingItems: RestingRouteView[] = useMemo(() => activeRestingRoutes(wf.resting, now, catalog), [wf.resting, now, catalog]);

  const baseHarnessItems = useMemo(
    () => catalog.map((h: ModelCatalogHarness) => ({ value: h.harness, label: h.label || h.harness })),
    [catalog],
  );
  const fromHarnessItems = useMemo(() => {
    if (draft?.from.harness && !baseHarnessItems.some((x) => x.value === draft.from.harness)) {
      return [...baseHarnessItems, { value: draft.from.harness, label: `${draft.from.harness}（未启用）` }];
    }
    return baseHarnessItems;
  }, [baseHarnessItems, draft?.from.harness]);
  const toHarnessItems = useMemo(() => {
    if (draft?.to.harness && !baseHarnessItems.some((x) => x.value === draft.to.harness)) {
      return [...baseHarnessItems, { value: draft.to.harness, label: `${draft.to.harness}（未启用）` }];
    }
    return baseHarnessItems;
  }, [baseHarnessItems, draft?.to.harness]);

  const fromModels: CatalogModelChoice[] = useMemo(
    () => (draft ? catalogModelsFor(catalog, draft.from.harness) : []),
    [catalog, draft],
  );
  const toModels: CatalogModelChoice[] = useMemo(
    () => (draft ? catalogModelsFor(catalog, draft.to.harness) : []),
    [catalog, draft],
  );
  const toEfforts = useMemo(
    () => (draft ? catalogEffortsFor(catalog, draft.to.harness, draft.to.model) : []),
    [catalog, draft],
  );

  const fromModelItems = useMemo(() => {
    const base = [
      { value: ALL_MODELS_SENTINEL, label: '全部模型' },
      ...fromModels.map((m) => ({ value: m.id, label: m.label })),
    ];
    if (draft?.from.model && !base.some((x) => x.value === draft.from.model)) {
      base.push({ value: draft.from.model, label: draft.from.model });
    }
    return base;
  }, [fromModels, draft?.from.model]);

  const toModelItems = useMemo(() => {
    const base = toModels.map((m) => ({ value: m.id, label: m.label }));
    if (draft?.to.model && !base.some((x) => x.value === draft.to.model)) {
      base.push({ value: draft.to.model, label: draft.to.model });
    }
    return base;
  }, [toModels, draft?.to.model]);

  const toEffortItems = useMemo(() => {
    const normalized: string = normalizeWorkerEffort(draft?.to.effort);
    const base = [
      { value: DEFAULT_EFFORT_SENTINEL, label: '模型默认' },
      ...toEfforts.map((e) => ({ value: e.value, label: e.label || e.value })),
    ];
    if (normalized && !base.some((x) => x.value === normalized)) {
      base.push({ value: normalized, label: normalized });
    }
    return base;
  }, [toEfforts, draft?.to.effort]);

  const onToggleEnabled = (next: boolean): void => {
    setWantEnabled(next);
    void ops.run('wf_enabled', workerSwitchPayload(kinds.enabled, next));
  };

  const onToggleRefusal = (next: boolean): void => {
    setWantRefusal(next);
    void ops.run('wf_refusal', workerSwitchPayload(kinds.on_refusal, next));
  };

  const openAdd = (): void => {
    const init: WorkerFailoverRule | null = pickDefaultRuleDraft(catalog, rules);
    if (!init) return;
    ops.clear?.('wf_rules');
    setEditIndex(-1);
    setDraft(init);
    setFormErr('');
  };

  const openEdit = (idx: number): void => {
    const target: WorkerFailoverRule | undefined = rules[idx];
    if (!target) return;
    ops.clear?.('wf_rules');
    setEditIndex(idx);
    setDraft({
      from: { harness: target.from.harness, model: target.from.model },
      to: {
        harness: target.to.harness,
        model: target.to.model,
        effort: normalizeWorkerEffort(target.to.effort),
      },
    });
    setFormErr('');
  };

  const closeEditor = (): void => {
    setEditIndex(null);
    setDraft(null);
    setFormErr('');
  };

  const onDeleteRule = (idx: number): void => {
    if (rulesBusy) return;
    const next: WorkerFailoverRule[] = rules.filter((_, i: number) => i !== idx);
    if (editIndex === idx) closeEditor();
    void ops.run('wf_rules', workerRulesPayload(next, kinds.rules));
  };

  const onSaveDraft = (): void => {
    if (!draft || rulesBusy) return;
    const activeIndex: number | null = editIndex !== null && editIndex >= 0 ? editIndex : null;
    const normalizedDraft: WorkerFailoverRule = {
      from: { harness: draft.from.harness.trim(), model: draft.from.model.trim() },
      to: {
        harness: draft.to.harness.trim(),
        model: draft.to.model.trim(),
        effort: normalizeWorkerEffort(draft.to.effort),
      },
    };
    // 仅校验当前正在编辑/新增的这一条，不因其他已存旧规则的原 Harness 停用而挡住保存
    const err: string | null = validateWorkerRuleDraft(normalizedDraft, rules, catalog, { editIndex: activeIndex, maxRules });
    if (err) {
      setFormErr(err);
      return;
    }
    const next: WorkerFailoverRule[] = activeIndex !== null
      ? rules.map((r: WorkerFailoverRule, i: number) => (i === activeIndex ? normalizedDraft : r))
      : [...rules, normalizedDraft];
    if (next.length > maxRules) {
      setFormErr(`最多配置 ${maxRules} 条备用规则`);
      return;
    }
    setFormErr('');
    void ops.run('wf_rules', workerRulesPayload(next, kinds.rules));
  };

  const updateFromHarness = (nextHarness: string | null): void => {
    if (!draft || !nextHarness) return;
    setFormErr('');
    setDraft({
      ...draft,
      from: { harness: nextHarness, model: '' },
    });
  };

  const updateFromModel = (nextModel: string | null): void => {
    if (!draft || nextModel === null) return;
    setFormErr('');
    setDraft({
      ...draft,
      from: { ...draft.from, model: nextModel === ALL_MODELS_SENTINEL ? '' : nextModel },
    });
  };

  const updateToHarness = (nextHarness: string | null): void => {
    if (!draft || !nextHarness) return;
    const models = catalogModelsFor(catalog, nextHarness);
    const firstModel = models[0];
    const normEffort: string = normalizeWorkerEffort(draft.to.effort);
    const keepEffort: string = firstModel && normEffort && firstModel.efforts.some((e) => e.value === normEffort)
      ? normEffort
      : '';
    setFormErr('');
    setDraft({
      ...draft,
      to: { harness: nextHarness, model: firstModel?.id ?? '', effort: keepEffort },
    });
  };

  const updateToModel = (nextModel: string | null): void => {
    if (!draft || !nextModel) return;
    const efforts = catalogEffortsFor(catalog, draft.to.harness, nextModel);
    const normEffort: string = normalizeWorkerEffort(draft.to.effort);
    const keepEffort: string = normEffort && efforts.some((e) => e.value === normEffort) ? normEffort : '';
    setFormErr('');
    setDraft({
      ...draft,
      to: { ...draft.to, model: nextModel, effort: keepEffort },
    });
  };

  const updateToEffort = (nextEffort: string | null): void => {
    if (!draft || nextEffort === null) return;
    setFormErr('');
    setDraft({
      ...draft,
      to: {
        ...draft.to,
        effort: nextEffort === DEFAULT_EFFORT_SENTINEL ? '' : normalizeWorkerEffort(nextEffort),
      },
    });
  };

  const emptyHint: string = shownRefusal
    ? '还没有备用规则。添加一条“原模型 → 备用模型”规则（例如 Claude Code → Gemini 4 Neon），遇到限流、额度用完、上游连续出错或安全拒答时即可自动换用备用模型。'
    : '还没有备用规则。添加一条“原模型 → 备用模型”规则（例如 Claude Code → Gemini 4 Neon），遇到限流、额度用完或上游连续出错时即可自动换用备用模型；安全拒答时会在停住卡提供「用备用模型接着做」主按钮。';

  return (
    <section className="st-sec wf-sec" id="worker-failover" ref={secRef} data-testid="settings-worker-failover">
      <h3 className="st-h">{wf.title || '干活话题备用池'}</h3>
      <p className="st-lead">
        {wf.note || '默认关闭；普通话题撞限流、额度用完或上游连续出错时按规则自动换用备用模型并携带交接摘要接着做，同一轮最多自动换一次。'}
      </p>
      <div className="st-list st-card">
        <Item
          label="启用干活话题备用池"
          desc="仅对普通话题生效；管家与专项负责人走上方「备用调度模型」"
          extra={<Receipt s={ops.st['wf_enabled']} />}
        >
          <Switch
            checked={shownEnabled}
            disabled={enabledPhase === 'saving'}
            aria-label="启用干活话题备用池"
            data-testid="wf-enabled-switch"
            onCheckedChange={onToggleEnabled}
          />
        </Item>

        <Item
          label="遇到安全拒答自动交接"
          desc="关闭时仅在停住卡放「用备用模型接着做」主按钮；开启后命中规则自动交接"
          extra={<Receipt s={ops.st['wf_refusal']} />}
        >
          <Switch
            checked={shownRefusal}
            disabled={refusalPhase === 'saving'}
            aria-label="遇到安全拒答自动交接"
            data-testid="wf-refusal-switch"
            onCheckedChange={onToggleRefusal}
          />
        </Item>

        <div className="wf-rules-block">
          <div className="wf-rules-head">
            <div className="wf-rules-title-row">
              <span className="wf-rules-title">备用规则</span>
              <span className="wf-rules-count" data-testid="wf-rules-count">
                {rules.length}/{maxRules}
              </span>
            </div>
            {rules.length < maxRules && editIndex === null ? (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={!catalog.length || rulesBusy}
                data-testid="wf-add-rule-btn"
                onClick={openAdd}
              >
                <Plus aria-hidden="true" />
                <span>添加规则</span>
              </Button>
            ) : null}
          </div>

          {!catalog.length ? (
            <p className="wf-muted-hint">当前未同步到可用模型目录，稍后刷新即可编辑规则。</p>
          ) : null}
          {!shownEnabled && rules.length > 0 ? (
            <p className="wf-muted-hint">备用池当前关闭，打开上方「启用干活话题备用池」后以下规则生效。</p>
          ) : null}
          {rules.length >= maxRules && editIndex === null ? (
            <p className="wf-muted-hint" data-testid="wf-rules-limit-hint">
              已达上限（最多 {maxRules} 条规则），可编辑或删掉已有规则后再添。
            </p>
          ) : null}

          {rules.length === 0 && editIndex === null ? (
            <div className="wf-empty" data-testid="wf-rules-empty">
              {emptyHint}
            </div>
          ) : null}

          {rules.length > 0 ? (
            <div className="wf-rule-list" data-testid="wf-rule-list">
              {rules.map((rule: WorkerFailoverRule, idx: number) => {
                const issue: string | null = workerRuleIssue(rule, catalog);
                return (
                  <div
                    key={`${rule.from.harness}:${rule.from.model}->${rule.to.harness}:${rule.to.model}:${idx}`}
                    className={`wf-rule-row${issue ? ' has-issue' : ''}`}
                    data-testid={`wf-rule-${idx}`}
                  >
                    <div className="wf-rule-main">
                      <div className="wf-rule-route">
                        <span className="wf-route-node">{formatRuleSide(rule.from, catalog, true)}</span>
                        <ArrowRight size={14} className="wf-arrow" aria-hidden="true" />
                        <span className="wf-route-node is-to">{formatRuleSide(rule.to, catalog, false)}</span>
                      </div>
                      <div className="wf-rule-acts">
                        <Button
                          type="button"
                          variant="quiet"
                          size="sm"
                          disabled={rulesBusy || !catalog.length}
                          data-testid={`wf-rule-edit-${idx}`}
                          onClick={() => openEdit(idx)}
                        >
                          <Pencil aria-hidden="true" />
                          <span>编辑</span>
                        </Button>
                        <Button
                          type="button"
                          variant="quiet"
                          size="sm"
                          disabled={rulesBusy}
                          data-testid={`wf-rule-del-${idx}`}
                          onClick={() => onDeleteRule(idx)}
                        >
                          <Trash2 aria-hidden="true" />
                          <span>删除</span>
                        </Button>
                      </div>
                    </div>
                    {issue ? (
                      <div className="wf-rule-issue" role="note" data-testid={`wf-rule-issue-${idx}`}>
                        {issue}
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          ) : null}

          {editIndex !== null && draft ? (
            <div className="wf-editor" data-testid="wf-rule-editor">
              <div className="wf-editor-head">{editIndex >= 0 ? `编辑第 ${editIndex + 1} 条规则` : '添加备用规则'}</div>
              <div className="wf-editor-groups">
                <div className="wf-editor-group">
                  <div className="wf-group-lbl">原模型（受限时触发）</div>
                  <div className="wf-field">
                    <span className="wf-field-lbl">原 Harness</span>
                    <Select value={draft.from.harness} onValueChange={updateFromHarness} items={fromHarnessItems}>
                      <SelectTrigger className="wf-select-trigger" aria-label="原 Harness" data-testid="wf-from-harness" placeholder="选择 Harness" />
                      <SelectContent>
                        {fromHarnessItems.map((h) => (
                          <SelectItem key={h.value} value={h.value}>{h.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="wf-field">
                    <span className="wf-field-lbl">原模型</span>
                    <Select
                      value={draft.from.model || ALL_MODELS_SENTINEL}
                      onValueChange={updateFromModel}
                      items={fromModelItems}
                    >
                      <SelectTrigger className="wf-select-trigger" aria-label="原模型" data-testid="wf-from-model" placeholder="全部模型" />
                      <SelectContent>
                        {fromModelItems.map((m) => (
                          <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>

                <div className="wf-editor-group">
                  <div className="wf-group-lbl">备用模型（换用的目标）</div>
                  <div className="wf-field">
                    <span className="wf-field-lbl">备用 Harness</span>
                    <Select value={draft.to.harness} onValueChange={updateToHarness} items={toHarnessItems}>
                      <SelectTrigger className="wf-select-trigger" aria-label="备用 Harness" data-testid="wf-to-harness" placeholder="选择 Harness" />
                      <SelectContent>
                        {toHarnessItems.map((h) => (
                          <SelectItem key={h.value} value={h.value}>{h.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="wf-field">
                    <span className="wf-field-lbl">备用模型</span>
                    <Select value={draft.to.model} onValueChange={updateToModel} items={toModelItems}>
                      <SelectTrigger className="wf-select-trigger" aria-label="备用模型" data-testid="wf-to-model" placeholder="选择备用模型" />
                      <SelectContent>
                        {toModelItems.map((m) => (
                          <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="wf-field">
                    <span className="wf-field-lbl">思考预算</span>
                    <Select
                      value={normalizeWorkerEffort(draft.to.effort) || DEFAULT_EFFORT_SENTINEL}
                      onValueChange={updateToEffort}
                      items={toEffortItems}
                    >
                      <SelectTrigger className="wf-select-trigger" aria-label="思考预算" data-testid="wf-to-effort" placeholder="模型默认" />
                      <SelectContent>
                        {toEffortItems.map((e) => (
                          <SelectItem key={e.value} value={e.value}>{e.label}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              </div>

              {formErr ? (
                <div className="wf-editor-err" role="alert" data-testid="wf-rule-error">
                  {formErr}
                </div>
              ) : null}

              <div className="wf-editor-foot">
                <Button type="button" variant="quiet" size="sm" disabled={rulesBusy} data-testid="wf-rule-cancel" onClick={closeEditor}>
                  取消
                </Button>
                <Button type="button" variant="brand" size="sm" disabled={rulesBusy} data-testid="wf-rule-save" onClick={onSaveDraft}>
                  {rulesBusy ? '保存中…' : '保存规则'}
                </Button>
              </div>
            </div>
          ) : null}

          <Receipt s={ops.st['wf_rules']} />
        </div>

        {restingItems.length > 0 ? (
          <div className="wf-resting" role="status" data-testid="wf-resting-list">
            <div className="wf-resting-head">
              <i className="wf-dot" aria-hidden="true" />
              <span>当前冷却中（{restingItems.length} 条线路暂停切入）</span>
            </div>
            <div className="wf-resting-list">
              {restingItems.map((item: RestingRouteView) => (
                <div key={item.key} className="wf-resting-row" data-testid="wf-resting-item">
                  <span className="wf-resting-name">{item.label}</span>
                  <span className="wf-resting-meta">
                    {item.reason} · 预计 {item.clock} 恢复{item.left ? `（${item.left}）` : ''}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </section>
  );
};
