/** 设置页「模型」页签「受限自动备用」区：统一对齐管家、专项负责人和普通话题的备用优先级列表，
 *  新增与编辑复用全站统一的 4 级 ModelFields 弹层（Harness → 供应商 → 模型 → 思考预算）。 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, Info, Pencil, Plus, Trash2 } from 'lucide-react';
import type {
  ModelCatalogHarness,
  SettingsWorkerFailover,
  WorkerFailoverChainItem,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { Switch } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from '../m/Sheet';
import { ModelFields } from '../ModelFields';
import type { CatalogSelection } from '../modelCatalog';
import { Receipt, type Ops } from '../settingsOps';
import {
  DEFAULT_MAX_CHAIN,
  activeRestingRoutes,
  chainItemIssue,
  chainWithSuggested,
  formatChainItem,
  isPriorityFailover,
  normalizeWorkerEffort,
  pickDefaultChainDraft,
  reorderChain,
  validateChainDraft,
  workerChainOf,
  workerChainPayload,
  workerKindsOf,
  workerSwitchPayload,
  type RestingRouteView,
} from '../workerFailover';
import { Item } from './parts';
import '../worker-failover.css';

/** 将后端 worker_failover.note 拆成规则要点，无 note 时回落默认说明 */
function failoverRuleBullets(note: string | undefined): string[] {
  const cleaned: string = (note ?? '').trim().replace(/^默认关[。．.]?\s*/u, '');
  if (cleaned) {
    return cleaned
      .split(/[。；;]+/u)
      .map((s: string) => s.trim())
      .filter(Boolean)
      .map((s: string) => `${s}。`);
  }
  return [
    '开启后按下方优先级顺位切换，自动跳过当前失败池和冷却中的线路；管家和专项负责人还会跳过接不了 Bridge 工具的模型。',
    '撞上持续限流、额度用完或上游连续出错（404 / 5xx）时自动切到第一条可用模型继续处理，同一轮最多换一次。',
    '普通话题跨引擎切换且写仓有未提交改动时不自动换，只在卡上提醒核对；失败卡和安全拒答卡均提供「用备用模型接着做」。',
  ];
}

/** 「受限自动备用」标题右侧点击触发的规则说明气泡（桌面与手机均可点，Esc 或点外部关闭） */
export const WorkerFailoverInfoPopover: React.FC<{ note?: string; backupTitle?: string }> = ({
  note,
}) => {
  const bullets: string[] = useMemo(() => failoverRuleBullets(note), [note]);
  return (
    <Popover>
      <PopoverTrigger
        render={
          <button type="button" className="wf-info-btn" data-testid="wf-info-trigger">
            <Info aria-hidden="true" />
            <span>规则说明</span>
          </button>
        }
      />
      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={6}
        title="什么时候自动换用备用模型"
        className="wf-info-pop"
        data-testid="wf-info-popover"
      >
        <ul className="wf-info-list">
          {bullets.map((line: string) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  );
};

/** 复用统一 4 级 .st-popx 弹层 / 手机 Sheet 的优先级条目编辑器（新增与编辑共用） */
const ChainItemPopover: React.FC<{
  title: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  catalog: readonly ModelCatalogHarness[];
  draft: WorkerFailoverChainItem | null;
  error: string;
  busy: boolean;
  trigger: React.ReactElement<{ onClick?: (e: React.MouseEvent) => void }>;
  onDraftChange: (next: CatalogSelection) => void;
  onSave: () => void;
  onCancel: () => void;
}> = ({
  title,
  open,
  onOpenChange,
  catalog,
  draft,
  error,
  busy,
  trigger,
  onDraftChange,
  onSave,
  onCancel,
}) => {
  const desktop: boolean = useIsDesktop();
  const close = useCallback(() => {
    if (!busy) onOpenChange(false);
  }, [busy, onOpenChange]);

  const content = draft ? (
    <>
      <ModelFields
        catalog={catalog}
        value={draft}
        onChange={onDraftChange}
        allowDefaultEffort
        defaultEffortLabel="模型默认"
        disabled={busy}
        testIdPrefix="wf-picker"
      />
      {error ? (
        <div className="wf-editor-err" role="alert" data-testid="wf-editor-err">
          {error}
        </div>
      ) : null}
      <div className="st-popx-foot end">
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          取消
        </Button>
        <Button type="button" variant="brand" size="sm" disabled={busy} onClick={onSave} data-testid="wf-save-btn">
          {busy ? '保存中…' : '保存'}
        </Button>
      </div>
    </>
  ) : null;

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={close} />
        <Popover open={open} onOpenChange={(next: boolean) => (!busy ? onOpenChange(next) : undefined)}>
          <PopoverTrigger render={trigger} />
          <PopoverContent
            side="bottom"
            align="end"
            sideOffset={8}
            aria-label={title}
            data-testid="wf-editor-pop"
            className="st-popx"
          >
            <div className="st-popx-h">{title}</div>
            {content}
          </PopoverContent>
        </Popover>
      </>
    );
  }

  return (
    <>
      {React.cloneElement(trigger, {
        onClick: (e: React.MouseEvent) => {
          trigger.props.onClick?.(e);
          if (!busy) onOpenChange(!open);
        },
      })}
      <Sheet open={open} onClose={close} title={title} className="st-pick-sheet">
        <div className="st-popx-sheet" data-testid="wf-editor-pop">
          {content}
        </div>
      </Sheet>
    </>
  );
};

export const WorkerFailoverCard: React.FC<{
  wf: SettingsWorkerFailover;
  catalog: readonly ModelCatalogHarness[];
  ops: Ops;
  now: number;
}> = ({ wf, catalog, ops, now }) => {
  const kinds = useMemo(() => workerKindsOf(wf), [wf]);
  const priorityMode: boolean = isPriorityFailover(wf);
  const maxChain: number = wf.max_chain && wf.max_chain > 0 ? wf.max_chain : DEFAULT_MAX_CHAIN;
  const chain: readonly WorkerFailoverChainItem[] = useMemo(() => workerChainOf(wf), [wf]);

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

  const shownEnabled: boolean = wantEnabled ?? wf.enabled;
  const shownRefusal: boolean = wantRefusal ?? wf.on_refusal;
  const rulesBusy: boolean = rulesPhase === 'saving';

  // 弹层编辑态：editIndex === null 关闭，-1 新增，>=0 编辑对应顺位
  const [editIndex, setEditIndex] = useState<number | null>(null);
  const [draft, setDraft] = useState<WorkerFailoverChainItem | null>(null);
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

  useEffect(() => {
    if (!wf.enabled && enabledPhase !== 'saving') {
      setEditIndex(null);
      setDraft(null);
      setFormErr('');
    }
  }, [wf.enabled, enabledPhase]);

  const restingItems: RestingRouteView[] = useMemo(
    () => activeRestingRoutes(wf.resting, now, catalog),
    [wf.resting, now, catalog],
  );

  const closeEditor = (): void => {
    setEditIndex(null);
    setDraft(null);
    setFormErr('');
  };

  const onToggleEnabled = (next: boolean): void => {
    if (rulesBusy) return;
    setWantEnabled(next);
    void ops.run('wf_enabled', workerSwitchPayload(kinds.enabled, next));
  };

  const onToggleRefusal = (next: boolean): void => {
    setWantRefusal(next);
    void ops.run('wf_refusal', workerSwitchPayload(kinds.on_refusal, next));
  };

  const openAdd = (): void => {
    const init: WorkerFailoverChainItem | null = pickDefaultChainDraft(catalog, chain);
    if (!init) return;
    ops.clear?.('wf_rules');
    setEditIndex(-1);
    setDraft(init);
    setFormErr('');
  };

  const openEdit = (idx: number): void => {
    const target: WorkerFailoverChainItem | undefined = chain[idx];
    if (!target) return;
    ops.clear?.('wf_rules');
    setEditIndex(idx);
    setDraft({
      harness: target.harness,
      provider: target.provider ?? '',
      model: target.model,
      effort: normalizeWorkerEffort(target.effort),
    });
    setFormErr('');
  };

  const saveChain = (next: readonly WorkerFailoverChainItem[]): void => {
    if (rulesBusy) return;
    void ops.run('wf_rules', workerChainPayload(next, kinds.rules));
  };

  const onDeleteItem = (idx: number): void => {
    if (rulesBusy) return;
    const next: WorkerFailoverChainItem[] = chain.filter((_, i: number) => i !== idx);
    if (editIndex === idx) closeEditor();
    saveChain(next);
  };

  const onMoveItem = (idx: number, delta: -1 | 1): void => {
    if (rulesBusy) return;
    const toIdx: number = idx + delta;
    if (toIdx < 0 || toIdx >= chain.length) return;
    if (editIndex !== null) closeEditor();
    saveChain(reorderChain(chain, idx, toIdx));
  };

  const onSaveDraft = (): void => {
    if (!draft || rulesBusy) return;
    const activeIndex: number | null = editIndex !== null && editIndex >= 0 ? editIndex : null;
    const normalized: WorkerFailoverChainItem = {
      harness: draft.harness.trim(),
      provider: (draft.provider ?? '').trim(),
      model: draft.model.trim(),
      effort: normalizeWorkerEffort(draft.effort),
    };
    const err: string | null = validateChainDraft(normalized, chain, catalog, {
      editIndex: activeIndex,
      maxChain,
    });
    if (err) {
      setFormErr(err);
      return;
    }
    const next: WorkerFailoverChainItem[] = activeIndex !== null
      ? chain.map((item: WorkerFailoverChainItem, i: number) => (i === activeIndex ? normalized : item))
      : [...chain, normalized];
    setFormErr('');
    saveChain(next);
  };

  // 管家和负责人没有能接手的备用：说清原因，机器上找得到能用的就给一键补上
  const scheduler = wf.scheduler?.issue ? wf.scheduler : undefined;
  const fixedChain: WorkerFailoverChainItem[] | null = scheduler ? chainWithSuggested(chain, scheduler.suggest, maxChain) : null;
  const replaced: number = fixedChain && fixedChain.length === chain.length ? fixedChain.findIndex((x: WorkerFailoverChainItem, i: number) => x !== chain[i]) : -1;
  const onFixScheduler = (): void => {
    if (!fixedChain || rulesBusy) return;
    if (editIndex !== null) closeEditor();
    saveChain(fixedChain);
  };

  const canAdd: boolean = catalog.length > 0 && chain.length < maxChain && !rulesBusy;
  const title: string = wf.title || (priorityMode ? '自动备用' : '普通话题自动备用');
  const closedDesc: string = !shownEnabled && chain.length > 0
    ? `管家、负责人和普通话题共用 · 已存 ${chain.length} 条顺位，开启后生效`
    : '管家、负责人和普通话题共用；限流、额度用完或上游出错时按优先级切换';

  return (
    <div data-testid="worker-failover-card">
      <Item label={title} desc={closedDesc}>
        <Switch
          checked={shownEnabled}
          disabled={rulesBusy || enabledPhase === 'saving'}
          aria-label={title}
          data-testid="wf-enabled-switch"
          onCheckedChange={onToggleEnabled}
        />
        <Receipt s={ops.st['wf_enabled']} cell />
      </Item>

      <Collapsible open={shownEnabled}>
        <CollapsiblePanel className="wf-fold-panel" data-testid="wf-body">
          <div className="wf-sub-fold">
            <div className="wf-rules-head">
              <div className="wf-rules-title-row">
                <span className="wf-rules-title">备用优先级</span>
                <span className="wf-rules-count" data-testid="wf-rule-count">
                  {chain.length}/{maxChain}
                </span>
              </div>
              {chain.length < maxChain ? (
                <ChainItemPopover
                  title="添加备用模型"
                  open={editIndex === -1}
                  onOpenChange={(nextOpen: boolean) => {
                    if (nextOpen) openAdd();
                    else closeEditor();
                  }}
                  catalog={catalog}
                  draft={editIndex === -1 ? draft : null}
                  error={formErr}
                  busy={rulesBusy}
                  onDraftChange={(next: CatalogSelection) => {
                    setFormErr('');
                    setDraft({
                      harness: next.harness,
                      provider: next.provider,
                      model: next.model,
                      effort: normalizeWorkerEffort(next.effort),
                    });
                  }}
                  onSave={onSaveDraft}
                  onCancel={closeEditor}
                  trigger={
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      className="wf-add-btn"
                      disabled={!canAdd}
                      data-testid="wf-add-rule-btn"
                    >
                      <Plus size={14} aria-hidden="true" />
                      添加备用模型
                    </Button>
                  }
                />
              ) : null}
            </div>

            {scheduler ? (
              <div className="wf-sched" role="status" data-testid="wf-scheduler-issue">
                <div className="wf-sched-text">
                  <span>{scheduler.words}</span>
                  {scheduler.suggest && fixedChain ? (
                    <span className="wf-sched-sub">
                      {replaced >= 0
                        ? `补上后，第 ${replaced + 1} 顺位换成 ${formatChainItem(scheduler.suggest, catalog)}`
                        : `补上后，${formatChainItem(scheduler.suggest, catalog)} 排在第 ${chain.length + 1} 顺位`}
                    </span>
                  ) : (
                    <span className="wf-sched-sub">这台机器上没找到现成能用的，请先启用一个支持 Bridge 工具的 Harness 或供应商</span>
                  )}
                </div>
                {fixedChain ? (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={rulesBusy}
                    data-testid="wf-scheduler-fix-btn"
                    onClick={onFixScheduler}
                  >
                    {rulesBusy ? '保存中…' : '补上可用备用'}
                  </Button>
                ) : null}
              </div>
            ) : null}

            {!catalog.length ? (
              <p className="wf-muted-hint">模型目录同步中，同步完成后可配置备用优先级。</p>
            ) : null}

            {chain.length === 0 ? (
              <div className="wf-empty" data-testid="wf-empty">
                还没有配置备用模型，点上方「添加备用模型」按优先顺位加入（第 1 顺位不可用或冷却时自动顺延下一条）。
              </div>
            ) : (
              <div className="wf-rule-list" data-testid="wf-rule-list">
                {chain.map((item: WorkerFailoverChainItem, idx: number) => {
                  const issue: string | null = chainItemIssue(item, catalog);
                  const routeText: string = formatChainItem(item, catalog);
                  return (
                    <div
                      key={`${item.harness}:${item.model}:${idx}`}
                      className={`wf-rule-row${issue ? ' has-issue' : ''}`}
                      data-testid={`wf-rule-row-${idx}`}
                    >
                      <div className="wf-rule-main">
                        <div className="wf-rule-route" title={`第 ${idx + 1} 顺位：${routeText}`}>
                          <span className="wf-rank" aria-label={`第 ${idx + 1} 顺位`}>{idx + 1}</span>
                          <span className="wf-route-node is-to">{routeText}</span>
                        </div>
                        <div className="wf-rule-acts">
                          {chain.length > 1 ? (
                            <>
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className="wf-move-btn"
                                disabled={rulesBusy || idx === 0}
                                aria-label={`将第 ${idx + 1} 顺位上移`}
                                title="上移顺位"
                                data-testid={`wf-up-rule-${idx}`}
                                onClick={() => onMoveItem(idx, -1)}
                              >
                                <ArrowUp size={13} aria-hidden="true" />
                              </Button>
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className="wf-move-btn"
                                disabled={rulesBusy || idx === chain.length - 1}
                                aria-label={`将第 ${idx + 1} 顺位下移`}
                                title="下移顺位"
                                data-testid={`wf-down-rule-${idx}`}
                                onClick={() => onMoveItem(idx, 1)}
                              >
                                <ArrowDown size={13} aria-hidden="true" />
                              </Button>
                            </>
                          ) : null}
                          <ChainItemPopover
                            title={`编辑第 ${idx + 1} 顺位`}
                            open={editIndex === idx}
                            onOpenChange={(nextOpen: boolean) => {
                              if (nextOpen) openEdit(idx);
                              else closeEditor();
                            }}
                            catalog={catalog}
                            draft={editIndex === idx ? draft : null}
                            error={formErr}
                            busy={rulesBusy}
                            onDraftChange={(next: CatalogSelection) => {
                              setFormErr('');
                              setDraft({
                                harness: next.harness,
                                provider: next.provider,
                                model: next.model,
                                effort: normalizeWorkerEffort(next.effort),
                              });
                            }}
                            onSave={onSaveDraft}
                            onCancel={closeEditor}
                            trigger={
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className="wf-act-btn"
                                disabled={rulesBusy || !catalog.length}
                                data-testid={`wf-edit-rule-${idx}`}
                              >
                                <Pencil size={13} aria-hidden="true" />
                                编辑
                              </Button>
                            }
                          />
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="wf-act-btn wf-del-btn"
                            disabled={rulesBusy}
                            data-testid={`wf-del-rule-${idx}`}
                            onClick={() => onDeleteItem(idx)}
                          >
                            <Trash2 size={13} aria-hidden="true" />
                            删除
                          </Button>
                        </div>
                      </div>
                      {issue ? (
                        <div className="wf-rule-issue" data-testid={`wf-rule-issue-${idx}`}>
                          {issue}
                        </div>
                      ) : null}
                      {item.scheduler_why && !item.notice ? (
                        <div className="wf-rule-note" data-testid={`wf-rule-scheduler-${idx}`}>
                          管家和负责人用不上：{item.scheduler_why}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}

            <Receipt s={ops.st['wf_rules']} />

            <div className="wf-sub-switch">
              <div className="st-item-t">
                <div className="st-item-l">遇到安全拒答自动交接</div>
                <div className="st-item-d">普通话题拒答一次就交接给下一条备用模型；管家和负责人一小时内拒答两次才换</div>
              </div>
              <div className="st-item-c">
                <Switch
                  checked={shownRefusal}
                  disabled={rulesBusy || refusalPhase === 'saving'}
                  aria-label="遇到安全拒答自动交接"
                  data-testid="wf-refusal-switch"
                  onCheckedChange={onToggleRefusal}
                />
                <Receipt s={ops.st['wf_refusal']} cell />
              </div>
            </div>

            {restingItems.length > 0 ? (
              <div className="wf-resting" data-testid="wf-resting">
                <div className="wf-resting-head">
                  <span className="wf-dot" aria-hidden="true" />
                  <span>以下线路刚受限，冷却期内不会被切过去</span>
                </div>
                <div className="wf-resting-list">
                  {restingItems.map((item: RestingRouteView) => (
                    <div key={item.key} className="wf-resting-row">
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
        </CollapsiblePanel>
      </Collapsible>
    </div>
  );
};
