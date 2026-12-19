/** 话题页与专项页原地托管入口（数据约定 v102）：
 *  - 读取条目上的 autonomy 与 effective_autonomy，在普通私聊话题和活跃专项上展示克制入口；
 *  - 点开可看生效档位、继承来源并一键停托、改档或改回跟随全局/专项，设信任档走已有 TrustConfirmDialog 二次确认；
 *  - 桌面端挂 Popover（窄屏自动随页头折叠进 ⋯ 菜单子视图），手机端提供 >= 44px 触控热区与底部 Sheet。 */
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { Check, ChevronRight, Shield, ShieldCheck, ShieldOff } from 'lucide-react';
import { toast } from 'sonner';
import type {
  AutonomyLevelRule,
  AutonomyOverrideMode,
  OutboxRequest,
  SettingsConfigPage,
  SettingsError,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { newOpId, useSettings, useWebOps } from '@client/src/hooks/use-workbench';
import { nextScopeLockEnd, pendingOps, scopeOpOf, type PendingOp, type ScopeOpState } from '@client/src/data/pendingOps';
import { Sheet } from './m/Sheet';
import { AWAITING_CONFIRM_WORD, opWords, plainReceipt } from './opWords';
import { pendingOpOf, sendOp, type OpResult } from './sendOp';
import { LEVEL_LABEL, describeLevelAllowedTypes, resolveAutonomyState, type AutonomyV2State } from './autonomy';
import {
  canProjectAutonomy,
  canTopicAutonomy,
  decideScopeOpDelivery,
  isActiveAutonomyProject,
  isEligibleAutonomyTopic,
  projectAutonomyPayload,
  resolveProjectAutonomyView,
  resolveTopicAutonomyView,
  topicAutonomyPayload,
  type ResolvedScopeAutonomy,
} from './autonomyScope';
import { TrustConfirmDialog } from './settings/AutonomyDialogs';
import './autonomy.css';

const DEFAULT_TRUST_RULE: AutonomyLevelRule = {
  wait_minutes: 5,
  max_per_topic: 5,
  max_hours: 4,
  allow_multi_q: true,
  allow_blocked: true,
};

const isConfigPage = (p: SettingsConfigPage | SettingsError | undefined): p is SettingsConfigPage =>
  !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';

function useAutonomyV2(): { v2: AutonomyV2State | null; trustRule: AutonomyLevelRule } {
  const { data } = useSettings();
  const rawCfg = data?.data?.config;
  const config: SettingsConfigPage | null = isConfigPage(rawCfg) ? rawCfg : null;
  const v2: AutonomyV2State | null = useMemo(
    () => (config?.autonomy_v2 ? resolveAutonomyState(config, Date.now() / 1000).v2 : null),
    [config],
  );
  return {
    v2,
    trustRule: v2?.levels.trust ?? DEFAULT_TRUST_RULE,
  };
}

export const ScopeAutonomyIcon: React.FC<{ tone: ResolvedScopeAutonomy['tone']; className?: string }> = ({ tone, className }) => {
  if (tone === 'manual') return <ShieldOff className={className} aria-hidden="true" />;
  if (tone === 'level' || tone === 'trust') return <ShieldCheck className={className} aria-hidden="true" />;
  return <Shield className={className} aria-hidden="true" />;
};

interface FeedbackState {
  tone: 'ok' | 'err' | 'warn';
  text: string;
}

/** 正在保存时的说法：停托说“停托中”，别的档位说“保存中”；有了回执才说已停托、已保存 */
export const savingWord = (mode: AutonomyOverrideMode): string => (mode === 'manual' ? '停托中…' : '保存中…');
/** 锁住时底下那行：为什么点不了、什么时候能再点 */
export const savingLine = (mode: AutonomyOverrideMode): string =>
  `${mode === 'manual' ? '正在停托' : '正在保存'}，等 Covey 处理完才能再改`;
/** 等满了还没等到 Covey 确认：不说已停托、已生效 */
export const unconfirmedWord = (mode: AutonomyOverrideMode): string => (mode === 'manual' ? '停托待确认' : '待确认');
export const unconfirmedLine = (mode: AutonomyOverrideMode): string =>
  `${mode === 'manual' ? '停托' : '改档'}还没等到 Covey 确认，上面选中的档位不一定已生效；再点一次同一档会重新发，也可以改成别的档`;

/** 一个目标的托管档位眼下在保存（saving，锁住）还是没等到确认（unconfirmed，放开但写待确认），和那条操作要改成的档位 */
export interface ScopeSaving {
  mode: AutonomyOverrideMode;
  state: ScopeOpState;
}
export const scopeWord = (s: ScopeSaving): string => (s.state === 'saving' ? savingWord(s.mode) : unconfirmedWord(s.mode));

/** 档位还没确认时面板正文、悬停说明用的这句：只说在等 Covey 确认，不说已停托、已生效（view 里的说明是按要改成的档位写的） */
export const scopeDetail = (s: ScopeSaving, view: Pick<ResolvedScopeAutonomy, 'inheritLabel'>): string => {
  const what: string = s.mode === 'manual'
    ? '停托'
    : `改成「${s.mode === 'inherit' ? view.inheritLabel : `${LEVEL_LABEL[s.mode]}托管`}」`;
  return s.state === 'saving' ? `正在${what}，等 Covey 确认后才生效` : `${what}还没等到 Covey 确认，不一定已生效`;
};

/** 胶囊、手机入口的悬停说明和无障碍名称：和徽标、面板正文看同一个状态 */
const chipTitle = (view: ResolvedScopeAutonomy, scope: ScopeSaving | null): string =>
  scope ? scopeDetail(scope, view) : view.detailText || view.ariaLabel;
const chipAria = (kind: 'topic' | 'project', view: ResolvedScopeAutonomy, scope: ScopeSaving | null): string =>
  scope ? `${kind === 'project' ? '专项' : '话题'}托管：${scopeWord(scope)}，${scopeDetail(scope, view)}，点击调整` : view.ariaLabel;

const modeOf = (op: PendingOp): AutonomyOverrideMode | null =>
  op.intent.type === 'topic_autonomy' || op.intent.type === 'project_autonomy' ? op.intent.mode : null;

/**
 * 话题或专项托管档位还没确认的那条操作，按 (kind, key) 查：本页和同站点、同账号的别的标签页发的都算（pendingOps 跨标签同步）。
 * 回执到了就没有；等满超时或过了发起时定下的截止时间（scopeLockEnd，发起的那页中途关了）从 saving 变成 unconfirmed：
 * 每个目标到点都重画一次（重画后再排下一个目标的到点）。
 */
export function useScopeSaving(): (kind: 'topic' | 'project', key: string) => ScopeSaving | null {
  const ops: readonly PendingOp[] = useSyncExternalStore(
    pendingOps.subscribeSnapshot,
    pendingOps.snapshotOps,
    pendingOps.snapshotOps,
  );
  const [tick, setTick] = useState<number>(0);
  useEffect(() => {
    const nowMs: number = Date.now();
    const next: number = nextScopeLockEnd(ops, nowMs);
    if (!Number.isFinite(next)) return undefined;
    const id = window.setTimeout(() => setTick((n: number) => n + 1), next - nowMs + 50);
    return () => window.clearTimeout(id);
  }, [ops, tick]);
  return useCallback(
    (kind: 'topic' | 'project', key: string): ScopeSaving | null => {
      const hit = scopeOpOf(ops, kind, key, Date.now());
      const mode: AutonomyOverrideMode | null = hit ? modeOf(hit.op) : null;
      return hit && mode ? { mode, state: hit.state } : null;
    },
    // tick：到点重画时换一个函数，用它的组件跟着重算
    [ops, tick],
  );
}

/** 发新的托管档位前先抢这个目标（pendingOps.claimScopeOp）：同站点、同账号的几个标签页在 IndexedDB 的同一笔读写事务里
 *  看有没有别的页在保存、没有就把这条记成发送中。抢到了返回 null，接着 sendOp 发（沿用这里登记的那条）；
 *  同一目标已经有在保存的（别的页刚抢到的、这页漏收广播不知道的）返回它，页面跟着显示保存中，不发 */
export async function claimScopeSend(qc: QueryClient, body: OutboxRequest): Promise<ScopeSaving | null> {
  const holder: PendingOp | undefined = await pendingOps.claimScopeOp(pendingOpOf(qc, body));
  if (!holder) return null;
  // scopeOpOf 只挑同一目标的托管档位操作，一定带档位
  return { mode: modeOf(holder) as AutonomyOverrideMode, state: 'saving' };
}

/** 发起 topic_autonomy / project_autonomy 的共用 hook（带信任档确认与行内回执） */
export function useScopeAutonomyAction(opts: {
  kind: 'topic' | 'project';
  targetKey: string;
  targetLabel: string;
  onDone?: () => void;
  /** 外部受控弹层/抽屉的实时开关状态与打开序号，防信任确认等异步操作完成时误关用户新点开的弹层 */
  openRef?: React.RefObject<boolean>;
  openSeqRef?: React.RefObject<number>;
}) {
  const qc = useQueryClient();
  const { trustRule } = useAutonomyV2();
  const [sending, setSending] = useState<boolean>(false);
  // 同一个目标正在保存（这一格、本页别处或别的标签页点的）：锁住，按那条操作的回执或截止时间放开；没等到确认的写待确认
  const scope: ScopeSaving | null = useScopeSaving()(opts.kind, opts.targetKey);
  const busy: boolean = sending || scope?.state === 'saving';
  const [feedback, setFeedback] = useState<FeedbackState | null>(null);
  const [confirmTrustOpen, setConfirmTrustOpen] = useState<boolean>(false);
  const mountedRef = useRef<boolean>(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const clearFeedback = useCallback((): void => setFeedback(null), []);

  const commit = useCallback(
    async (mode: AutonomyOverrideMode, confirm = false): Promise<void> => {
      if (busy) return;
      const startedOpen: boolean = opts.openRef ? opts.openRef.current : true;
      const startedSeq: number = opts.openSeqRef?.current ?? 0;
      setSending(true);
      setFeedback(null);
      const body: OutboxRequest = opts.kind === 'project'
        ? {
            op_id: newOpId(),
            kind: 'project_autonomy',
            project_key: opts.targetKey,
            payload: projectAutonomyPayload(mode, confirm) as unknown as Record<string, unknown>,
          }
        : {
            op_id: newOpId(),
            kind: 'topic_autonomy',
            topic_key: opts.targetKey,
            payload: topicAutonomyPayload(mode, confirm) as unknown as Record<string, unknown>,
          };
      const other: ScopeSaving | null = await claimScopeSend(qc, body);
      if (other) {
        if (mountedRef.current) {
          setSending(false);
          setFeedback({ tone: 'warn', text: savingLine(other.mode) });
        }
        return;
      }
      const r: OpResult = await sendOp(body, qc);
      const mounted: boolean = mountedRef.current;
      if (mounted) setSending(false);
      const delivery = decideScopeOpDelivery({
        phase: r.phase,
        startedOpen,
        nowOpen: opts.openRef ? opts.openRef.current : true,
        startedSeq,
        nowSeq: opts.openSeqRef?.current ?? 0,
        mounted,
        hasOnDone: Boolean(opts.onDone),
      });
      if (r.phase === 'done') {
        const msg: string = plainReceipt(r.message) || '已保存';
        if (delivery === 'close_and_toast') {
          setFeedback(null);
          opts.onDone?.();
          toast.success(msg);
          return;
        }
        if (delivery === 'toast') {
          if (mounted) setFeedback(null);
          toast.success(msg);
          return;
        }
        setFeedback({ tone: 'ok', text: msg });
        return;
      }
      if (r.phase === 'timeout') {
        const line = `${AWAITING_CONFIRM_WORD}：${opWords('timeout')}`;
        if (delivery === 'toast') toast(line);
        else setFeedback({ tone: 'warn', text: line });
        return;
      }
      const errLine: string = opWords(r.phase, r.message);
      if (delivery === 'toast') toast.error(errLine);
      else setFeedback({ tone: 'err', text: errLine });
    },
    [busy, opts, qc],
  );

  const pick = useCallback(
    (mode: AutonomyOverrideMode, curMode: AutonomyOverrideMode): void => {
      if (busy) return;
      // 同一档本来不用再发；没等到确认（待确认）时再点一次就是要重发一次
      if (mode === curMode && scope?.state !== 'unconfirmed') {
        opts.onDone?.();
        return;
      }
      if (mode === 'trust') {
        setConfirmTrustOpen(true);
        return;
      }
      void commit(mode, false);
    },
    [busy, commit, opts, scope],
  );

  const trustDialog = (
    <TrustConfirmDialog
      open={confirmTrustOpen}
      actionLabel={`将${opts.targetLabel}设为${LEVEL_LABEL.trust}档托管`}
      trustRule={trustRule}
      busy={busy}
      onCancel={() => setConfirmTrustOpen(false)}
      onConfirm={() => {
        setConfirmTrustOpen(false);
        void commit('trust', true);
      }}
    />
  );

  return { busy, scope, feedback, clearFeedback, pick, trustDialog };
}

/** 话题 / 专项原地托管面板主体（供桌面 Popover、页头 ⋯ 子视图、手机 Sheet 共用） */
export const ScopeAutonomyPanelBody: React.FC<{
  kind: 'topic' | 'project';
  view: ResolvedScopeAutonomy;
  levels?: AutonomyV2State['levels'] | null;
  busy: boolean;
  /** 还没确认的那条（本页或别的标签页发的）：在保存写“停托中…”“保存中…”，没等到确认写“待确认”，都不写成已生效 */
  scope?: ScopeSaving | null;
  feedback: FeedbackState | null;
  onPick: (mode: AutonomyOverrideMode) => void;
  onNavigateSettings?: () => void;
}> = ({ kind, view, levels, busy, scope = null, feedback, onPick, onNavigateSettings }) => {
  const options: readonly {
    mode: AutonomyOverrideMode;
    label: string;
    desc: string;
    tone?: 'manual' | 'trust';
  }[] = [
    {
      mode: 'inherit',
      label: view.inheritLabel,
      desc: view.inheritDesc,
    },
    {
      mode: 'manual',
      label: '手动停托',
      desc: kind === 'project' ? '本专项下未单设的话题都等你本人回' : '本话题所有问题卡都等你本人回',
      tone: 'manual',
    },
    {
      mode: 'light',
      label: '轻度托管',
      desc: `${describeLevelAllowedTypes('light')}，每窗最多 1 次`,
    },
    {
      mode: 'standard',
      label: '标准托管',
      desc: `${describeLevelAllowedTypes('standard', levels?.standard)}按推荐项继续`,
    },
    {
      mode: 'trust',
      label: '信任托管',
      desc: `${describeLevelAllowedTypes('trust', levels?.trust)}，需二次确认`,
      tone: 'trust',
    },
  ];

  return (
    <div className="aut-sc-panel" data-testid={`${kind}-autonomy-panel`}>
      <div className="aut-sc-sum" data-testid={`${kind}-autonomy-summary`}>
        <div className="aut-sc-sum-top">
          <span className={`aut-sc-badge tone-${view.tone} short`} data-testid={`${kind}-autonomy-status`} data-saving={scope?.state}>
            <ScopeAutonomyIcon tone={view.tone} />
            <span>{scope ? scopeWord(scope) : view.statusLabel}</span>
          </span>
          <span className="aut-sc-src" data-testid={`${kind}-autonomy-source`}>{view.sourceLabel}</span>
        </div>
        {scope ? (
          <p className="aut-sc-detail" data-testid={`${kind}-autonomy-detail`} data-saving={scope.state}>{scopeDetail(scope, view)}</p>
        ) : view.detailText && !(view.effectiveLevel && view.detailText.startsWith(`${view.statusLabel} · `)) ? (
          <p className="aut-sc-detail" data-testid={`${kind}-autonomy-detail`}>{view.detailText}</p>
        ) : null}
        {view.windowNote ? (
          <p className="aut-sc-win">{view.windowNote}</p>
        ) : null}
      </div>

      <div className="aut-sc-opts" role="radiogroup" aria-label={kind === 'project' ? '专项托管档位' : '话题托管档位'}>
        {options.map((opt) => {
          const active: boolean = view.ownMode === opt.mode;
          return (
            <button
              key={opt.mode}
              type="button"
              role="radio"
              aria-checked={active}
              disabled={busy}
              className={`aut-sc-opt${active ? ' is-on' : ''}${opt.tone ? ` is-${opt.tone}` : ''}`}
              data-testid={`${kind}-autonomy-opt-${opt.mode}`}
              onClick={() => onPick(opt.mode)}
            >
              <span className="aut-sc-opt-main">
                <span className="aut-sc-opt-t">{opt.label}</span>
                <span className="aut-sc-opt-d">{opt.desc}</span>
              </span>
              {active ? <Check className="aut-sc-opt-chk" aria-hidden="true" /> : null}
            </button>
          );
        })}
      </div>

      {busy ? (
        <div className="aut-pop-rc" role="status" data-testid={`${kind}-autonomy-saving`}>
          {scope?.state === 'saving' ? savingLine(scope.mode) : '正在更新…'}
        </div>
      ) : feedback ? (
        <div
          className={`aut-pop-rc is-${feedback.tone}`}
          role={feedback.tone === 'err' ? 'alert' : 'status'}
          data-testid={`${kind}-autonomy-feedback`}
        >
          {feedback.text}
        </div>
      ) : scope?.state === 'unconfirmed' ? (
        <div className="aut-pop-rc is-warn" role="status" data-testid={`${kind}-autonomy-unconfirmed`}>
          {unconfirmedLine(scope.mode)}
        </div>
      ) : null}

      <div className="aut-pop-foot">
        <Link
          to="/settings/autonomy"
          className="aut-pop-link"
          data-testid={`${kind}-autonomy-settings-link`}
          onClick={onNavigateSettings}
        >
          <span>管理全局范围与时段</span>
          <ChevronRight aria-hidden="true" />
        </Link>
      </div>
    </div>
  );
};

/** 桌面话题页头克制轻胶囊（仅普通私聊话题且后端认 topic_autonomy 时渲染） */
export const TopicAutonomyChip: React.FC<{
  topic: SnapshotTopic;
  project?: SnapshotProject;
}> = ({ topic, project }) => {
  const webOps = useWebOps();
  const { v2 } = useAutonomyV2();
  const [open, setOpen] = useState<boolean>(false);
  const openRef = useRef<boolean>(false);
  openRef.current = open;
  const openSeqRef = useRef<number>(0);
  const close = useCallback((): void => setOpen(false), []);

  const eligible: boolean = isEligibleAutonomyTopic(topic) && canTopicAutonomy(webOps);
  const view = useMemo(
    () => resolveTopicAutonomyView(topic, project, v2),
    [topic, project, v2],
  );
  const targetLabel: string = topic.number ? `T${topic.number} ${topic.title}` : `本话题`;
  const act = useScopeAutonomyAction({
    kind: 'topic',
    targetKey: topic.key,
    targetLabel,
    onDone: close,
    openRef,
    openSeqRef,
  });

  const handleOpenChange = useCallback(
    (next: boolean): void => {
      if (next) {
        openSeqRef.current += 1;
        act.clearFeedback();
      }
      setOpen(next);
    },
    [act],
  );

  if (!eligible) return null;

  return (
    <>
      <RouteCloseGuard open={open} onClose={close} />
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          render={(
            <button
              type="button"
              className={`aut-sc-chip tone-${view.tone}${view.ownMode !== 'inherit' ? ' is-explicit' : ''} short`}
              data-testid="topic-autonomy-chip"
              data-autonomy-mode={view.ownMode}
              data-autonomy-saving={act.scope?.state}
              title={chipTitle(view, act.scope)}
              aria-label={chipAria('topic', view, act.scope)}
            >
              <ScopeAutonomyIcon tone={view.tone} className="aut-sc-chip-ic" />
              <span>{act.scope ? scopeWord(act.scope) : view.chipLabel}</span>
            </button>
          )}
        />
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={6}
          className="aut-sc-pop"
          data-testid="topic-autonomy-popover"
          aria-label="话题托管设置"
        >
          <ScopeAutonomyPanelBody
            kind="topic"
            view={view}
            levels={v2?.levels}
            busy={act.busy}
            scope={act.scope}
            feedback={act.feedback}
            onPick={(mode) => {
              if (mode === 'trust') setOpen(false);
              act.pick(mode, view.ownMode);
            }}
            onNavigateSettings={close}
          />
        </PopoverContent>
      </Popover>
      {act.trustDialog}
    </>
  );
};

/** 手机话题页顶栏 44×44px 纯图标原地入口（不挤标题，点击弹出底部 Sheet） */
export const TopicAutonomyMobileTrigger: React.FC<{
  topic: SnapshotTopic;
  project?: SnapshotProject;
}> = ({ topic, project }) => {
  const webOps = useWebOps();
  const { v2 } = useAutonomyV2();
  const [open, setOpen] = useState<boolean>(false);
  const openRef = useRef<boolean>(false);
  openRef.current = open;
  const openSeqRef = useRef<number>(0);
  const close = useCallback((): void => setOpen(false), []);

  const eligible: boolean = isEligibleAutonomyTopic(topic) && canTopicAutonomy(webOps);
  const view = useMemo(
    () => resolveTopicAutonomyView(topic, project, v2),
    [topic, project, v2],
  );
  const targetLabel: string = topic.number ? `T${topic.number} ${topic.title}` : '本话题';
  const act = useScopeAutonomyAction({
    kind: 'topic',
    targetKey: topic.key,
    targetLabel,
    onDone: close,
    openRef,
    openSeqRef,
  });

  if (!eligible) return null;

  return (
    <>
      <button
        type="button"
        className={`aut-m-head-btn tone-${view.tone}${view.ownMode !== 'inherit' ? ' is-explicit' : ''}`}
        data-testid="topic-mobile-autonomy-btn"
        data-autonomy-mode={view.ownMode}
        data-autonomy-saving={act.scope?.state}
        title={chipTitle(view, act.scope)}
        aria-label={chipAria('topic', view, act.scope)}
        aria-busy={act.scope?.state === 'saving' ? true : undefined}
        aria-expanded={open}
        onClick={() => {
          openSeqRef.current += 1;
          act.clearFeedback();
          setOpen(true);
        }}
      >
        <ScopeAutonomyIcon tone={view.tone} />
        {view.ownMode !== 'inherit' ? <i className="aut-m-head-dot" aria-hidden="true" /> : null}
      </button>
      <Sheet open={open} onClose={close} title="话题托管设置">
        <ScopeAutonomyPanelBody
          kind="topic"
          view={view}
          levels={v2?.levels}
          busy={act.busy}
          scope={act.scope}
          feedback={act.feedback}
          onPick={(mode) => {
            if (mode === 'trust') setOpen(false);
            act.pick(mode, view.ownMode);
          }}
          onNavigateSettings={close}
        />
      </Sheet>
      {act.trustDialog}
    </>
  );
};

/** 话题页头 ⋯ 菜单 / 手机更多面板内嵌使用的话题托管主体 */
export const TopicAutonomyInlinePanel: React.FC<{
  topic: SnapshotTopic;
  project?: SnapshotProject;
  onDone?: () => void;
  onNavigateSettings?: () => void;
}> = ({ topic, project, onDone, onNavigateSettings }) => {
  const { v2 } = useAutonomyV2();
  const view = useMemo(
    () => resolveTopicAutonomyView(topic, project, v2),
    [topic, project, v2],
  );
  const targetLabel: string = topic.number ? `T${topic.number} ${topic.title}` : '本话题';
  const act = useScopeAutonomyAction({
    kind: 'topic',
    targetKey: topic.key,
    targetLabel,
    onDone,
  });
  return (
    <>
      <ScopeAutonomyPanelBody
        kind="topic"
        view={view}
        levels={v2?.levels}
        busy={act.busy}
        scope={act.scope}
        feedback={act.feedback}
        onPick={(mode) => act.pick(mode, view.ownMode)}
        onNavigateSettings={onNavigateSettings}
      />
      {act.trustDialog}
    </>
  );
};

/** 桌面专项页头克制轻胶囊（仅活跃专项且后端认 project_autonomy 时渲染） */
export const ProjectAutonomyChip: React.FC<{
  project: SnapshotProject;
}> = ({ project }) => {
  const webOps = useWebOps();
  const { v2 } = useAutonomyV2();
  const [open, setOpen] = useState<boolean>(false);
  const openRef = useRef<boolean>(false);
  openRef.current = open;
  const openSeqRef = useRef<number>(0);
  const close = useCallback((): void => setOpen(false), []);

  const eligible: boolean = isActiveAutonomyProject(project) && canProjectAutonomy(webOps);
  const view = useMemo(
    () => resolveProjectAutonomyView(project, v2),
    [project, v2],
  );
  const act = useScopeAutonomyAction({
    kind: 'project',
    targetKey: project.key,
    targetLabel: `专项「${project.title}」`,
    onDone: close,
    openRef,
    openSeqRef,
  });

  const handleOpenChange = useCallback(
    (next: boolean): void => {
      if (next) {
        openSeqRef.current += 1;
        act.clearFeedback();
      }
      setOpen(next);
    },
    [act],
  );

  if (!eligible) return null;

  return (
    <>
      <RouteCloseGuard open={open} onClose={close} />
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          render={(
            <button
              type="button"
              className={`aut-sc-chip tone-${view.tone}${view.ownMode !== 'inherit' ? ' is-explicit' : ''} short`}
              data-testid="project-autonomy-chip"
              data-autonomy-mode={view.ownMode}
              data-autonomy-saving={act.scope?.state}
              title={chipTitle(view, act.scope)}
              aria-label={chipAria('project', view, act.scope)}
            >
              <ScopeAutonomyIcon tone={view.tone} className="aut-sc-chip-ic" />
              <span>{act.scope ? scopeWord(act.scope) : view.chipLabel}</span>
            </button>
          )}
        />
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={6}
          className="aut-sc-pop"
          data-testid="project-autonomy-popover"
          aria-label="专项托管设置"
        >
          <ScopeAutonomyPanelBody
            kind="project"
            view={view}
            levels={v2?.levels}
            busy={act.busy}
            scope={act.scope}
            feedback={act.feedback}
            onPick={(mode) => {
              if (mode === 'trust') setOpen(false);
              act.pick(mode, view.ownMode);
            }}
            onNavigateSettings={close}
          />
        </PopoverContent>
      </Popover>
      {act.trustDialog}
    </>
  );
};

/** 专项页头 ⋯ 菜单与手机底部 Sheet 内嵌使用的专项托管主体 */
export const ProjectAutonomyInlinePanel: React.FC<{
  project: SnapshotProject;
  onDone?: () => void;
  onNavigateSettings?: () => void;
}> = ({ project, onDone, onNavigateSettings }) => {
  const { v2 } = useAutonomyV2();
  const view = useMemo(
    () => resolveProjectAutonomyView(project, v2),
    [project, v2],
  );
  const act = useScopeAutonomyAction({
    kind: 'project',
    targetKey: project.key,
    targetLabel: `专项「${project.title}」`,
    onDone,
  });
  return (
    <>
      <ScopeAutonomyPanelBody
        kind="project"
        view={view}
        levels={v2?.levels}
        busy={act.busy}
        scope={act.scope}
        feedback={act.feedback}
        onPick={(mode) => act.pick(mode, view.ownMode)}
        onNavigateSettings={onNavigateSettings}
      />
      {act.trustDialog}
    </>
  );
};

/** 话题/专项的托管摘要（供手机 ⋯ 面板入口行、窄屏菜单行和专项页的入口行显示短状态）。
 *  chipLabel 和胶囊上那几个字同一个说法：改档还没等到 Covey 确认时说“停托中…”“停托待确认”，不按要改成的档位说已停托 */
export interface ScopeAutonomySummary {
  eligible: boolean;
  view: ResolvedScopeAutonomy | null;
  chipLabel: string;
}

export function useTopicAutonomySummary(
  topic: SnapshotTopic | undefined,
  project?: SnapshotProject,
): ScopeAutonomySummary {
  const webOps = useWebOps();
  const { v2 } = useAutonomyV2();
  const eligible: boolean = Boolean(topic && isEligibleAutonomyTopic(topic) && canTopicAutonomy(webOps));
  const view = useMemo(
    () => (topic && eligible ? resolveTopicAutonomyView(topic, project, v2) : null),
    [topic, project, v2, eligible],
  );
  const scope: ScopeSaving | null = useScopeSaving()('topic', topic?.key ?? '');
  return { eligible, view, chipLabel: scope ? scopeWord(scope) : view?.chipLabel ?? '' };
}

export function useProjectAutonomySummary(project: SnapshotProject | undefined): ScopeAutonomySummary {
  const webOps = useWebOps();
  const { v2 } = useAutonomyV2();
  const eligible: boolean = Boolean(project && isActiveAutonomyProject(project) && canProjectAutonomy(webOps));
  const view = useMemo(
    () => (project && eligible ? resolveProjectAutonomyView(project, v2) : null),
    [project, v2, eligible],
  );
  const scope: ScopeSaving | null = useScopeSaving()('project', project?.key ?? '');
  return { eligible, view, chipLabel: scope ? scopeWord(scope) : view?.chipLabel ?? '' };
}
