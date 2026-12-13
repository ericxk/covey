/** 设置页「托管范围」下的左细线覆盖子列表与轻量添加选择器：
 *  - 读取 config.autonomy_v2.overrides（叠加 pendingOps 乐观状态），沿用模型页备用规则的发丝线行列表风格；
 *  - 支持按专项/话题原地改档、停托或移除，并提供轻量「添加专项或话题」筛选弹窗（过滤群话题、直答、管家与负责人）；
 *  - 设信任档复用已有 TrustConfirmDialog 二次确认，操作走 v102 的 project_autonomy 与 topic_autonomy 并接入 pendingOps/opTrack。 */
import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Check, FolderKanban, MessageSquare, Plus, Search, X } from 'lucide-react';
import type { AutonomyOverrideMode, OutboxRequest, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select';
import { Segmented, type SegmentedItem } from '@/components/ui/tabs';
import { SETTINGS_KEY, newOpId, useSnapshot, useWebOps } from '@client/src/hooks/use-workbench';
import { pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { overlayFresh } from '@client/src/data/opCore';
import { TopicBadge } from '../RoleAvatar';
import { AWAITING_CONFIRM_WORD, opWords, plainReceipt } from '../opWords';
import { sendOp, type OpResult } from '../sendOp';
import { savingInStore, savingLine, scopeWord, useScopeSaving, type ScopeSaving } from '../AutonomyScopeControl';
import { LEVEL_LABEL, describeLevelAllowedTypes, type AutonomyV2State } from '../autonomy';
import {
  EXPLICIT_OVERRIDE_MODES,
  OVERRIDE_MODE_LABEL,
  SCOPE_BRIDGE_MAX_HOLD_MS,
  canProjectAutonomy,
  canTopicAutonomy,
  filterAutonomyCandidates,
  isScopeBridgeSettled,
  mergeAutonomyOverrides,
  mergePendingScopeChanges,
  nextPickerModeOnCandidate,
  projectAutonomyPayload,
  topicAutonomyPayload,
  type AutonomyCandidate,
  type ExplicitOverrideMode,
  type OverrideProjectRow,
  type OverrideTopicRow,
  type PendingScopeChange,
  type SettledScopeBridgeEntry,
} from '../autonomyScope';
import { TrustConfirmDialog } from './AutonomyDialogs';

interface ScopeTargetReq {
  kind: 'project' | 'topic';
  id: string;
  label: string;
  mode: AutonomyOverrideMode;
}

interface InlineFeedback {
  tone: 'ok' | 'err' | 'warn';
  text: string;
}

function usePendingScopeChanges(): readonly PendingScopeChange[] {
  const snapOps: readonly PendingOp[] = useSyncExternalStore(
    (cb: () => void) => pendingOps.subscribeSnapshot(cb),
    () => pendingOps.snapshotOps(),
    () => pendingOps.snapshotOps(),
  );
  return useMemo(() => {
    const nowMs: number = Date.now();
    const out: PendingScopeChange[] = [];
    for (const op of snapOps) {
      if (!overlayFresh(op, nowMs)) continue;
      if (op.intent.type === 'project_autonomy' && op.projectKey) {
        out.push({ kind: 'project', id: op.projectKey, mode: op.intent.mode, createdAt: op.createdAt });
      } else if (op.intent.type === 'topic_autonomy' && op.topicKey) {
        out.push({ kind: 'topic', id: op.topicKey, mode: op.intent.mode, createdAt: op.createdAt });
      }
    }
    return out;
  }, [snapOps]);
}

const describePickMode = (mode: ExplicitOverrideMode, v2: AutonomyV2State): string => {
  if (mode === 'manual') return '所有问题卡等你本人回';
  if (mode === 'light') return `${describeLevelAllowedTypes('light')}，每窗 1 次`;
  if (mode === 'standard') return `${describeLevelAllowedTypes('standard', v2.levels.standard)}按推荐推进`;
  return `${describeLevelAllowedTypes('trust', v2.levels.trust)}，需二次确认`;
};

/** 轻量「添加专项或话题」选择器弹窗（与 ScheduleEditorDialog 同源 Base UI Dialog） */
const ScopeAddDialog: React.FC<{
  open: boolean;
  v2: AutonomyV2State;
  projects: readonly SnapshotProject[];
  topics: readonly SnapshotTopic[];
  existingProjects: ReadonlyMap<string, AutonomyOverrideMode>;
  existingTopics: ReadonlyMap<string, AutonomyOverrideMode>;
  allowProject: boolean;
  allowTopic: boolean;
  busy: boolean;
  /** 选中的目标正在保存（本页别处或别的标签页点的）时不让提交 */
  scopeOf: (kind: 'project' | 'topic', key: string) => ScopeSaving | null;
  onClose: () => void;
  onCommit: (req: ScopeTargetReq) => void;
}> = ({
  open,
  v2,
  projects,
  topics,
  existingProjects,
  existingTopics,
  allowProject,
  allowTopic,
  busy,
  scopeOf,
  onClose,
  onCommit,
}) => {
  const defaultPickMode: ExplicitOverrideMode = v2.scopeMode === 'all_except' ? 'manual' : v2.defaultLevel;
  const [query, setQuery] = useState<string>('');
  const [tab, setTab] = useState<'all' | 'project' | 'topic'>('all');
  const [selected, setSelected] = useState<AutonomyCandidate | null>(null);
  const [mode, setMode] = useState<ExplicitOverrideMode>(defaultPickMode);
  const [modeTouched, setModeTouched] = useState<boolean>(false);
  const prevOpenRef = useRef<boolean>(false);

  // 弹窗持续挂载；每次由关转开时按当下范围默认档重置表单，避免同页切范围后预选停在旧默认档
  useEffect(() => {
    const justOpened: boolean = open && !prevOpenRef.current;
    prevOpenRef.current = open;
    if (!justOpened) return;
    setQuery('');
    setTab('all');
    setSelected(null);
    setMode(defaultPickMode);
    setModeTouched(false);
  }, [open, defaultPickMode]);

  const resetAndClose = (): void => {
    setQuery('');
    setTab('all');
    setSelected(null);
    setMode(defaultPickMode);
    setModeTouched(false);
    onClose();
  };

  const tabItems: SegmentedItem<string>[] = useMemo(() => {
    const list: SegmentedItem<string>[] = [];
    if (allowProject && allowTopic) list.push({ value: 'all', label: '全部' });
    if (allowProject) list.push({ value: 'project', label: '专项' });
    if (allowTopic) list.push({ value: 'topic', label: '话题' });
    return list;
  }, [allowProject, allowTopic]);

  const effectiveTab: 'all' | 'project' | 'topic' = allowProject && allowTopic
    ? tab
    : allowProject
      ? 'project'
      : 'topic';

  const { items, totalMatched } = useMemo(
    () =>
      filterAutonomyCandidates({
        query,
        tab: effectiveTab,
        projects,
        topics,
        existingProjects,
        existingTopics,
        allowProject,
        allowTopic,
        limit: 40,
      }),
    [query, effectiveTab, projects, topics, existingProjects, existingTopics, allowProject, allowTopic],
  );

  const pickCandidate = (item: AutonomyCandidate): void => {
    setSelected(item);
    setMode((cur: ExplicitOverrideMode) => nextPickerModeOnCandidate(cur, defaultPickMode, modeTouched, item.existingMode));
  };

  const selScope: ScopeSaving | null = selected ? scopeOf(selected.kind, selected.id) : null;
  const selSaving: boolean = selScope?.state === 'saving';

  const submit = (): void => {
    if (!selected || busy || selSaving) return;
    const label: string = selected.kind === 'project'
      ? `专项「${selected.title}」`
      : selected.number
        ? `T${selected.number} ${selected.title}`
        : `话题「${selected.title}」`;
    const req: ScopeTargetReq = {
      kind: selected.kind,
      id: selected.id,
      label,
      mode,
    };
    resetAndClose();
    onCommit(req);
  };

  return (
    <Dialog open={open} onOpenChange={(next: boolean) => { if (!next) resetAndClose(); }}>
      <DialogContent
        title="添加专项或话题覆盖"
        description="仅列出活跃专项与普通私聊话题；群聊、直答、管家和负责人话题不会自动推进。"
        size="md"
        data-testid="autonomy-scope-add-dialog"
      >
        <div className="aut-dlg-form">
          <div className="aut-picker-top">
            <div className="aut-picker-search">
              <Search aria-hidden="true" />
              <Input
                value={query}
                className="pl-8"
                placeholder="搜专项名、T 号或话题标题"
                aria-label="筛选专项或话题"
                data-testid="autonomy-scope-search-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              />
            </div>
            {tabItems.length > 1 ? (
              <Segmented
                size="sm"
                label="筛选对象类型"
                value={effectiveTab}
                items={tabItems}
                className="aut-seg"
                data-testid="autonomy-scope-tab-seg"
                onValueChange={(val: string) => setTab(val as 'all' | 'project' | 'topic')}
              />
            ) : null}
          </div>

          <div className="aut-picker-list" role="listbox" aria-label="可单设的专项与话题" data-testid="autonomy-scope-candidate-list">
            {items.length === 0 ? (
              <div className="aut-picker-empty" data-testid="autonomy-scope-candidate-empty">
                {query.trim()
                  ? '没有匹配的活跃专项或普通私聊话题'
                  : '当前没有可添加的活跃专项或普通私聊话题'}
              </div>
            ) : (
              items.map((item: AutonomyCandidate) => {
                const isSel: boolean = selected?.kind === item.kind && selected.id === item.id;
                return (
                  <button
                    key={`${item.kind}:${item.id}`}
                    type="button"
                    role="option"
                    aria-selected={isSel}
                    className={`aut-picker-row${isSel ? ' is-sel' : ''}`}
                    data-testid={`autonomy-scope-cand-${item.kind}-${item.id}`}
                    onClick={() => pickCandidate(item)}
                  >
                    <span className="aut-picker-ic" aria-hidden="true">
                      {item.kind === 'project' ? <FolderKanban /> : <MessageSquare />}
                    </span>
                    <span className="aut-picker-main">
                      <span className="aut-picker-trow">
                        {item.kind === 'topic' && item.number ? (
                          <TopicBadge number={item.number} />
                        ) : (
                          <span className="aut-ovr-kind short">{item.kind === 'project' ? '专项' : '话题'}</span>
                        )}
                        <span className="aut-picker-title">{item.title}</span>
                      </span>
                      <span className="aut-picker-sub">{item.sub}</span>
                    </span>
                    {item.existingMode ? (
                      <span className="aut-ovr-tag short">已设 · {OVERRIDE_MODE_LABEL[item.existingMode]}</span>
                    ) : null}
                    {isSel ? <Check className="aut-picker-chk" aria-hidden="true" /> : null}
                  </button>
                );
              })
            )}
          </div>
          {totalMatched > items.length ? (
            <div className="aut-dlg-hint">
              已显示前 {items.length} 项（共 {totalMatched} 项匹配），输入关键词可快速定位。
            </div>
          ) : null}

          <div className="aut-dlg-field">
            <label className="aut-dlg-lbl">设为哪种托管档位</label>
            <div className="aut-chip-row" role="radiogroup" aria-label="目标托管档位">
              {EXPLICIT_OVERRIDE_MODES.map((m: ExplicitOverrideMode) => (
                <button
                  key={m}
                  type="button"
                  role="radio"
                  aria-checked={mode === m}
                  className={`aut-chip-btn${mode === m ? ' is-on' : ''}${m === 'trust' ? ' is-warn' : ''}`}
                  data-testid={`autonomy-scope-pick-mode-${m}`}
                  onClick={() => {
                    setMode(m);
                    setModeTouched(true);
                  }}
                >
                  {OVERRIDE_MODE_LABEL[m]}
                </button>
              ))}
            </div>
            <div className="aut-dlg-hint">{describePickMode(mode, v2)}</div>
            {selScope?.state === 'saving' ? (
              <div className="aut-dlg-hint" role="status" data-testid="autonomy-scope-add-saving">{`这个目标${savingLine(selScope.mode)}`}</div>
            ) : null}
          </div>
        </div>
        <DialogFooter className="aut-dlg-foot aut-scope-add-foot">
          <Button type="button" variant="secondary" disabled={busy} onClick={resetAndClose}>
            取消
          </Button>
          <Button
            type="button"
            variant="brand"
            disabled={busy || !selected || selSaving}
            data-testid="autonomy-scope-add-submit"
            onClick={submit}
          >
            {mode === 'trust' ? '下一步：确认信任档' : '保存设置'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export const AutonomyScopePanel: React.FC<{
  v2: AutonomyV2State;
  editable: boolean;
  scopeSaving: boolean;
  onSwitchAllExcept: () => void;
}> = ({ v2, editable, scopeSaving, onSwitchAllExcept }) => {
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const webOps = useWebOps();
  const pendingChanges = usePendingScopeChanges();
  // 正在保存的目标（本页别处或别的标签页点的也算）：那一行锁住，按那条操作的回执放开
  const scopeOf = useScopeSaving();

  const allowProject: boolean = canProjectAutonomy(webOps);
  const allowTopic: boolean = canTopicAutonomy(webOps);
  const canAdd: boolean = editable && (allowProject || allowTopic);
  const supported: boolean = Boolean(v2.raw.overrides !== undefined || allowProject || allowTopic);

  const [addOpen, setAddOpen] = useState<boolean>(false);
  const [busyKey, setBusyKey] = useState<string>('');
  const [feedback, setFeedback] = useState<InlineFeedback | null>(null);
  const [pendingTrust, setPendingTrust] = useState<ScopeTargetReq | null>(null);
  // 桥接发件落盘后等待 overrides 刷新收敛的窗口（等 overrides 真收敛再撤，既防操作闪回也不压住场外改动）
  const [settledBridge, setSettledBridge] = useState<ReadonlyMap<string, SettledScopeBridgeEntry>>(() => new Map());
  const prevPendingRef = useRef<Map<string, PendingScopeChange>>(new Map());

  const topics: readonly SnapshotTopic[] = snap?.topics ?? [];
  const projects: readonly SnapshotProject[] = snap?.projects ?? [];

  // 跨组件操作（如双栏另一侧话题页/专项页改托管）在 pendingOps 因快照收敛撤掉时，若 overrides 尚未跟上则自动接棒桥接
  useEffect(() => {
    const curMap = new Map<string, PendingScopeChange>();
    for (const ch of pendingChanges) curMap.set(`${ch.kind}:${ch.id}`, ch);
    const prevMap = prevPendingRef.current;
    prevPendingRef.current = curMap;
    const toBridge: [string, SettledScopeBridgeEntry][] = [];
    for (const [k, ch] of prevMap) {
      if (curMap.has(k) || settledBridge.has(k)) continue;
      const snapMatched: boolean = ch.kind === 'project'
        ? (projects.find((x) => x.key === ch.id)?.autonomy ?? 'inherit') === ch.mode
        : (topics.find((x) => x.key === ch.id)?.autonomy ?? 'inherit') === ch.mode;
      if (!snapMatched) continue;
      const entry: SettledScopeBridgeEntry = {
        ...ch,
        pending: false,
        baseRaw: v2.raw.overrides,
        doneAt: Date.now(),
      };
      if (!isScopeBridgeSettled(entry, v2.raw.overrides, projects, entry.doneAt)) {
        toBridge.push([k, entry]);
      }
    }
    if (toBridge.length > 0) {
      setSettledBridge((prev) => {
        const next = new Map(prev);
        for (const [k, entry] of toBridge) {
          if (!next.has(k)) next.set(k, entry);
        }
        return next;
      });
    }
  }, [pendingChanges, projects, topics, v2.raw.overrides, settledBridge]);

  useEffect(() => {
    if (settledBridge.size === 0) return;
    const nowMs: number = Date.now();
    let changed = false;
    const next = new Map(settledBridge);
    const liveKeys = new Set<string>(pendingChanges.map((c) => `${c.kind}:${c.id}`));
    let earliestExpire = Infinity;
    let latestDoneAt = -Infinity;
    for (const [k, entry] of settledBridge) {
      if (liveKeys.has(k)) continue;
      if (isScopeBridgeSettled(entry, v2.raw.overrides, projects, nowMs)) {
        next.delete(k);
        changed = true;
      } else if (entry.doneAt > 0) {
        earliestExpire = Math.min(earliestExpire, entry.doneAt + SCOPE_BRIDGE_MAX_HOLD_MS);
        latestDoneAt = Math.max(latestDoneAt, entry.doneAt);
      }
    }
    if (changed) {
      setSettledBridge(next);
      return;
    }
    if (Number.isFinite(earliestExpire)) {
      const waitMs: number = Math.max(50, earliestExpire - nowMs);
      const expireTimer = window.setTimeout(() => {
        const at = Date.now();
        setSettledBridge((prev) => {
          let dirty = false;
          const pruned = new Map(prev);
          for (const [k, entry] of prev) {
            if (isScopeBridgeSettled(entry, v2.raw.overrides, projects, at)) {
              pruned.delete(k);
              dirty = true;
            }
          }
          return dirty ? pruned : prev;
        });
      }, waitMs);
      const shouldNudge: boolean = Number.isFinite(latestDoneAt) && nowMs - latestDoneAt < 5000;
      const refreshTimer = shouldNudge
        ? window.setTimeout(() => {
            void qc.invalidateQueries({ queryKey: SETTINGS_KEY });
          }, 1500)
        : undefined;
      return () => {
        window.clearTimeout(expireTimer);
        if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
      };
    }
    return undefined;
  }, [projects, v2.raw.overrides, pendingChanges, settledBridge, qc]);

  const mergedPending = useMemo(
    (): readonly PendingScopeChange[] => mergePendingScopeChanges(pendingChanges, settledBridge),
    [pendingChanges, settledBridge],
  );

  const view = useMemo(
    () => mergeAutonomyOverrides(v2.raw.overrides, mergedPending, topics, projects),
    [v2.raw.overrides, mergedPending, topics, projects],
  );

  const existingProjects = useMemo(() => {
    const m = new Map<string, AutonomyOverrideMode>();
    for (const p of view.projects) m.set(p.id, p.mode);
    return m;
  }, [view.projects]);

  const existingTopics = useMemo(() => {
    const m = new Map<string, AutonomyOverrideMode>();
    for (const t of view.topics) m.set(t.id, t.mode);
    return m;
  }, [view.topics]);

  /** 同一个目标正在保存时不再发第二条：说一句等它有回执，返回 true */
  const refuseWhileSaving = (req: ScopeTargetReq): boolean => {
    const scope: ScopeSaving | null = scopeOf(req.kind, req.id);
    if (scope?.state !== 'saving') return false;
    setFeedback({ tone: 'warn', text: `${req.label}${savingLine(scope.mode)}` });
    return true;
  };

  const sendOverride = async (req: ScopeTargetReq, confirmTrust = false): Promise<void> => {
    if (refuseWhileSaving(req)) return;
    const tag = `${req.kind}:${req.id}`;
    setBusyKey(tag);
    setFeedback(null);
    const other: ScopeSaving | null = await savingInStore(req.kind, req.id);
    if (other) {
      setBusyKey('');
      setFeedback({ tone: 'warn', text: `${req.label}${savingLine(other.mode)}` });
      return;
    }
    const existingBridge = settledBridge.get(tag);
    const prevMode: AutonomyOverrideMode | undefined = existingBridge && existingBridge.baseRaw === v2.raw.overrides
      ? existingBridge.prevMode
      : req.kind === 'project'
        ? (existingProjects.get(req.id) ?? projects.find((x) => x.key === req.id)?.autonomy)
        : (existingTopics.get(req.id) ?? topics.find((x) => x.key === req.id)?.autonomy);
    const bridgeEntry: SettledScopeBridgeEntry = {
      kind: req.kind,
      id: req.id,
      mode: req.mode,
      createdAt: Date.now(),
      pending: false,
      prevMode,
      baseRaw: v2.raw.overrides,
      doneAt: 0,
    };
    setSettledBridge((prev) => {
      const next = new Map(prev);
      next.set(tag, bridgeEntry);
      return next;
    });
    const body: OutboxRequest = req.kind === 'project'
      ? {
          op_id: newOpId(),
          kind: 'project_autonomy',
          project_key: req.id,
          payload: projectAutonomyPayload(req.mode, confirmTrust) as unknown as Record<string, unknown>,
        }
      : {
          op_id: newOpId(),
          kind: 'topic_autonomy',
          topic_key: req.id,
          payload: topicAutonomyPayload(req.mode, confirmTrust) as unknown as Record<string, unknown>,
        };
    const r: OpResult = await sendOp(body, qc);
    setBusyKey('');
    if (r.phase === 'done') {
      const msg: string = plainReceipt(r.message) || '已保存';
      const unchanged: boolean = typeof r.message === 'string' && r.message.includes('没变');
      setSettledBridge((prev) => {
        if (prev.get(tag) !== bridgeEntry) return prev;
        const next = new Map(prev);
        if (unchanged) next.delete(tag);
        else next.set(tag, { ...bridgeEntry, doneAt: Date.now() });
        return next;
      });
      setFeedback({ tone: 'ok', text: msg });
      return;
    }
    setSettledBridge((prev) => {
      if (prev.get(tag) !== bridgeEntry) return prev;
      const next = new Map(prev);
      next.delete(tag);
      return next;
    });
    if (r.phase === 'timeout') {
      setFeedback({ tone: 'warn', text: `${AWAITING_CONFIRM_WORD}：${opWords('timeout')}` });
      return;
    }
    setFeedback({ tone: 'err', text: opWords(r.phase, r.message) });
  };

  const requestChange = (req: ScopeTargetReq): void => {
    if (!editable || busyKey || refuseWhileSaving(req)) return;
    if (req.mode === 'trust') {
      setPendingTrust(req);
      return;
    }
    void sendOverride(req, false);
  };

  const projectModeItems = useMemo(
    () => [
      { value: 'inherit', label: '跟随全局' },
      { value: 'manual', label: '手动停托' },
      { value: 'light', label: '轻度' },
      { value: 'standard', label: '标准' },
      { value: 'trust', label: '信任' },
    ],
    [],
  );

  const topicModeItems = (hasProject: boolean) => [
    { value: 'inherit', label: hasProject ? '跟随专项' : '跟随全局' },
    { value: 'manual', label: '手动停托' },
    { value: 'light', label: '轻度' },
    { value: 'standard', label: '标准' },
    { value: 'trust', label: '信任' },
  ];

  // 旧后端未下发 v102 能力时：保持一期仅在 allowlist 下展示提示条的兼容回退
  if (!supported) {
    if (v2.scopeMode !== 'allowlist') return null;
    return (
      <div className="aut-scope-sub" data-testid="autonomy-allowlist-notice">
        <div className="aut-scope-empty">
          <span>
            {v2.allowlistEmpty
              ? '当前为「只托勾选」，尚未勾选专项或话题，暂不自动推进。'
              : `当前为「只托勾选」，已勾选 ${v2.pickedCount} 项专项或话题会照常按时段推进。`}
          </span>
          {v2.allowlistEmpty && editable ? (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              data-testid="autonomy-scope-switch-allexcept"
              disabled={scopeSaving}
              onClick={onSwitchAllExcept}
            >
              切到全托排除并启用
            </Button>
          ) : null}
        </div>
      </div>
    );
  }

  const effectiveAllowlistEmpty: boolean = v2.scopeMode === 'allowlist' && view.picked === 0;
  const countParts: string[] = [];
  if (view.picked > 0) countParts.push(`${view.picked} 项托管`);
  if (view.exempt > 0) countParts.push(`${view.exempt} 项停托`);
  const summaryMeta: string = view.totalCount > 0
    ? `共 ${view.totalCount} 项${countParts.length ? `（${countParts.join(' · ')}）` : ''}`
    : v2.scopeMode === 'allowlist'
      ? '尚未勾选'
      : '还没有单设';

  return (
    <div
      className="aut-scope-sub"
      data-testid={v2.scopeMode === 'allowlist' ? 'autonomy-allowlist-notice' : 'autonomy-overrides-panel'}
    >
      <div className="aut-ovr-head" data-testid="autonomy-overrides-head">
        <div className="aut-ovr-title-row">
          <span className="aut-ovr-title">
            {v2.scopeMode === 'allowlist' ? '已勾选与单独设置' : '专项与话题例外'}
          </span>
          <span className="aut-ovr-cnt short" data-testid="autonomy-overrides-count">
            {summaryMeta}
          </span>
        </div>
        {canAdd ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="aut-ovr-add-btn"
            disabled={Boolean(busyKey)}
            data-testid="autonomy-scope-add-btn"
            onClick={() => setAddOpen(true)}
          >
            <Plus aria-hidden="true" />
            <span>添加专项或话题</span>
          </Button>
        ) : null}
      </div>

      {effectiveAllowlistEmpty ? (
        <div className="aut-scope-empty" data-testid="autonomy-allowlist-empty-bar">
          <span>
            {view.exempt > 0
              ? `当前为「只托勾选」，仅设置了 ${view.exempt} 项停托，尚未勾选要托管的专项或话题，暂不自动推进。`
              : '当前为「只托勾选」，尚未勾选专项或话题，暂不自动推进。'}
          </span>
          {editable ? (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              data-testid="autonomy-scope-switch-allexcept"
              disabled={scopeSaving}
              onClick={onSwitchAllExcept}
            >
              切到全托排除并启用
            </Button>
          ) : null}
        </div>
      ) : view.totalCount === 0 ? (
        <div className="aut-ovr-empty" data-testid="autonomy-overrides-empty">
          全部普通私聊话题默认按{v2.defaultLevelLabel}档跟随；需要单独停托或改档时点上方「添加专项或话题」。
        </div>
      ) : null}

      {view.projects.length > 0 || view.topics.length > 0 ? (
        <div className="aut-ovr-list" data-testid="autonomy-overrides-list">
          {view.projects.map((p: OverrideProjectRow) => {
            const scope: ScopeSaving | null = scopeOf('project', p.id);
            const saving: boolean = scope?.state === 'saving';
            const rowBusy: boolean = busyKey === `project:${p.id}` || p.pending || saving;
            const rowEditable: boolean = editable && allowProject;
            return (
              <div
                key={`project:${p.id}`}
                className={`aut-ovr-row${rowBusy ? ' is-pending' : ''}`}
                data-testid={`autonomy-ovr-project-${p.id}`}
              >
                <div className="aut-ovr-main">
                  <div className="aut-ovr-name-line">
                    <span className="aut-ovr-kind short">专项</span>
                    <Link
                      to={`/projects/${encodeURIComponent(p.id)}`}
                      className="aut-ovr-link ui-hit"
                      title={p.name}
                    >
                      <span className="aut-ovr-link-tx">{p.name}</span>
                    </Link>
                    {scope ? (
                      <span className="aut-ovr-saving short" data-testid="autonomy-ovr-saving" data-state={scope.state}>{scopeWord(scope)}</span>
                    ) : p.pending ? <span className="aut-ovr-saving short">同步中…</span> : null}
                  </div>
                  <div className="aut-ovr-sub">作用于该专项下所有未单独设置的话题</div>
                </div>
                <div className="aut-ovr-ctl">
                  {rowEditable ? (
                    <>
                      <Select
                        value={p.mode}
                        items={projectModeItems}
                        disabled={Boolean(busyKey) || saving}
                        onValueChange={(next: string | null) => {
                          if (!next || next === p.mode) return;
                          requestChange({
                            kind: 'project',
                            id: p.id,
                            label: `专项「${p.name}」`,
                            mode: next as AutonomyOverrideMode,
                          });
                        }}
                      >
                        <SelectTrigger
                          className={`aut-ovr-sel${p.mode === 'manual' ? ' is-manual' : p.mode === 'trust' ? ' is-trust' : ''}`}
                          aria-label={`调整专项「${p.name}」的托管档位`}
                          data-testid={`autonomy-ovr-project-select-${p.id}`}
                        />
                        <SelectContent>
                          {projectModeItems.map((it) => (
                            <SelectItem key={it.value} value={it.value}>{it.label}</SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <Button
                        type="button"
                        variant="quiet"
                        size="sm"
                        className="aut-ovr-rm"
                        disabled={Boolean(busyKey) || saving}
                        aria-label={`移除专项「${p.name}」的单独设置`}
                        title="移除单独设置，恢复跟随全局"
                        data-testid={`autonomy-ovr-project-remove-${p.id}`}
                        onClick={() =>
                          requestChange({
                            kind: 'project',
                            id: p.id,
                            label: `专项「${p.name}」`,
                            mode: 'inherit',
                          })
                        }
                      >
                        <X aria-hidden="true" />
                      </Button>
                    </>
                  ) : (
                    <span className="aut-ovr-tag short">{OVERRIDE_MODE_LABEL[p.mode]}</span>
                  )}
                </div>
              </div>
            );
          })}

          {view.topics.map((t: OverrideTopicRow) => {
            const scope: ScopeSaving | null = scopeOf('topic', t.id);
            const saving: boolean = scope?.state === 'saving';
            const rowBusy: boolean = busyKey === `topic:${t.id}` || t.pending || saving;
            const rowEditable: boolean = editable && allowTopic;
            const items = topicModeItems(Boolean(t.projectId));
            const label: string = t.number ? `T${t.number} ${t.title}` : `话题「${t.title}」`;
            return (
              <div
                key={`topic:${t.id}`}
                className={`aut-ovr-row${rowBusy ? ' is-pending' : ''}`}
                data-testid={`autonomy-ovr-topic-${t.id}`}
              >
                <div className="aut-ovr-main">
                  <div className="aut-ovr-name-line">
                    {t.number ? (
                      <TopicBadge number={t.number} />
                    ) : (
                      <span className="aut-ovr-kind short">话题</span>
                    )}
                    <Link
                      to={`/topics/${encodeURIComponent(t.id)}`}
                      className="aut-ovr-link ui-hit"
                      title={t.title}
                    >
                      <span className="aut-ovr-link-tx">{t.title}</span>
                    </Link>
                    {scope ? (
                      <span className="aut-ovr-saving short" data-testid="autonomy-ovr-saving" data-state={scope.state}>{scopeWord(scope)}</span>
                    ) : t.pending ? <span className="aut-ovr-saving short">同步中…</span> : null}
                  </div>
                  {t.projectName || !t.inSnapshot ? (
                    <div className="aut-ovr-sub">
                      {t.projectName
                        ? `专项：${t.projectName}`
                        : '更早话题'}
                    </div>
                  ) : null}
                </div>
                <div className="aut-ovr-ctl">
                  {rowEditable ? (
                    <>
                      <Select
                        value={t.mode}
                        items={items}
                        disabled={Boolean(busyKey) || saving}
                        onValueChange={(next: string | null) => {
                          if (!next || next === t.mode) return;
                          requestChange({
                            kind: 'topic',
                            id: t.id,
                            label,
                            mode: next as AutonomyOverrideMode,
                          });
                        }}
                      >
                        <SelectTrigger
                          className={`aut-ovr-sel${t.mode === 'manual' ? ' is-manual' : t.mode === 'trust' ? ' is-trust' : ''}`}
                          aria-label={`调整${label}的托管档位`}
                          data-testid={`autonomy-ovr-topic-select-${t.id}`}
                        />
                        <SelectContent>
                          {items.map((it) => (
                            <SelectItem key={it.value} value={it.value}>{it.label}</SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <Button
                        type="button"
                        variant="quiet"
                        size="sm"
                        className="aut-ovr-rm"
                        disabled={Boolean(busyKey) || saving}
                        aria-label={`移除${label}的单独设置`}
                        title={t.projectId ? '移除单独设置，恢复跟随专项' : '移除单独设置，恢复跟随全局'}
                        data-testid={`autonomy-ovr-topic-remove-${t.id}`}
                        onClick={() =>
                          requestChange({
                            kind: 'topic',
                            id: t.id,
                            label,
                            mode: 'inherit',
                          })
                        }
                      >
                        <X aria-hidden="true" />
                      </Button>
                    </>
                  ) : (
                    <span className="aut-ovr-tag short">{OVERRIDE_MODE_LABEL[t.mode]}</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {view.topicsTruncated ? (
        <div className="aut-ovr-foot" data-testid="autonomy-overrides-truncated">
          已列出最近 {view.topics.length} 个单设话题，共 {view.topicsTotal} 个；其余可在对应话题页查看或调整。
        </div>
      ) : null}

      {feedback ? (
        <div
          className={`aut-ovr-rc is-${feedback.tone}`}
          role={feedback.tone === 'err' ? 'alert' : 'status'}
          data-testid="autonomy-overrides-feedback"
        >
          {feedback.text}
        </div>
      ) : null}

      <ScopeAddDialog
        open={addOpen}
        v2={v2}
        projects={projects}
        topics={topics}
        existingProjects={existingProjects}
        existingTopics={existingTopics}
        allowProject={allowProject}
        allowTopic={allowTopic}
        busy={Boolean(busyKey)}
        scopeOf={scopeOf}
        onClose={() => setAddOpen(false)}
        onCommit={requestChange}
      />

      <TrustConfirmDialog
        open={pendingTrust !== null}
        actionLabel={pendingTrust ? `将${pendingTrust.label}设为${LEVEL_LABEL.trust}档托管` : ''}
        trustRule={v2.levels.trust}
        busy={Boolean(busyKey) || (pendingTrust !== null && scopeOf(pendingTrust.kind, pendingTrust.id)?.state === 'saving')}
        onCancel={() => setPendingTrust(null)}
        onConfirm={() => {
          if (!pendingTrust || refuseWhileSaving(pendingTrust)) return;
          const target = pendingTrust;
          setPendingTrust(null);
          void sendOverride(target, true);
        }}
      />
    </div>
  );
};
