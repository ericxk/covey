import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowLeftRight,
  Info,
  Lock,
  MoreHorizontal,
  PauseCircle,
  PlayCircle,
  RefreshCw,
  ShieldCheck,
  Unlock,
} from 'lucide-react';
import type { QuotaAccount, QuotaAccountPayload, QuotaAction, QuotaSource } from '@shared/api.interface';
import { Button, IconButton } from '@client/src/components/ui/button';
import { Dialog, DialogContent, DialogFooter } from '@client/src/components/ui/dialog';
import { DrawerTitle, Sheet, SheetContent } from '@client/src/components/ui/drawer';
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from '@client/src/components/ui/menu';
import { ACTIVE_TOPICS_SCOPE, affectedTopicsForSwitch, groupQuotaBrief, maskEmail, type QuotaGroupOption } from './quota';
import type { QuotaAccountRowMeta, QuotaSourceControls } from './quotaSelectors';

export interface BusyAccountOp {
  sourceId: string;
  action: QuotaAction;
  accountName?: string;
}

export interface SwitchDialogTarget {
  source: QuotaSource;
  account: QuotaAccount;
  defaultGroup: string;
}

interface ActionMenuProps {
  desktop: boolean;
  source: QuotaSource;
  account: QuotaAccount;
  meta: QuotaAccountRowMeta;
  ctrl: QuotaSourceControls;
  busyOp: BusyAccountOp | null;
  anyBusy: boolean;
  onOpenSwitch: (source: QuotaSource, account: QuotaAccount) => void;
  onRunAction: (source: QuotaSource, payload: QuotaAccountPayload) => void;
}

/** 行尾「⋯」操作菜单：桌面用 Base UI Menu，手机用底部 Sheet，常驻可见不靠悬停 */
export const AccountActionMenu: React.FC<ActionMenuProps> = ({
  desktop,
  source,
  account,
  meta,
  ctrl,
  busyOp,
  anyBusy,
  onOpenSwitch,
  onRunAction,
}) => {
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);
  const lockedBusy: boolean = anyBusy || busyOp !== null;
  const probingThis: boolean = busyOp?.sourceId === source.id && busyOp.action === 'probe' && busyOp.accountName === account.name;
  const usable: boolean = meta.status.usableForSwitch;
  const probeCooling: boolean = meta.probeCooldownSec > 0;
  const probeHint: string = probingThis
    ? '探测中'
    : probeCooling
      ? `冷却 ${meta.probeCooldownSec} 秒`
      : '不耗 token';

  const triggerPauseOrResume = (): void => {
    setSheetOpen(false);
    const action: QuotaAction = meta.isPaused ? 'resume' : 'pause';
    onRunAction(source, { source: source.id, action, name: account.name });
  };

  const triggerLockOrAuto = (): void => {
    setSheetOpen(false);
    if (meta.isLockedToMe) {
      onRunAction(source, { source: source.id, action: 'auto' });
      return;
    }
    onRunAction(source, { source: source.id, action: 'only', name: account.name });
  };

  const triggerProbe = (): void => {
    setSheetOpen(false);
    onRunAction(source, { source: source.id, action: 'probe', name: account.name });
  };

  const triggerSwitch = (): void => {
    setSheetOpen(false);
    onOpenSwitch(source, account);
  };

  const showPauseOrResume: boolean = meta.isPaused ? ctrl.canResume : ctrl.canPause;
  const showLockOrUnlock: boolean = meta.isLockedToMe ? ctrl.canAuto : ctrl.canOnly;

  if (desktop) {
    return (
      <Menu>
        <MenuTrigger
          render={(
            <IconButton
              label={`操作 ${account.name}`}
              size="sm"
              className="mq-more-btn size-7"
              data-testid={`quota-more-${account.name}`}
            >
              <MoreHorizontal aria-hidden="true" />
            </IconButton>
          )}
        />
        <MenuContent align="end" className="mq-menu-pop min-w-[224px] p-1.5">
          <div className="mq-menu-head">
            <div className="mq-menu-acct">{account.name}</div>
            {account.login ? <div className="mq-menu-email">{account.login}</div> : null}
          </div>
          {ctrl.canUse ? (
            <MenuItem
              disabled={!usable || lockedBusy}
              className="text-brand-ink [&_svg]:text-brand-ink"
              hint={meta.status.unusableHint || undefined}
              onClick={triggerSwitch}
              data-testid={`quota-act-use-${account.name}`}
            >
              <ArrowLeftRight aria-hidden="true" />
              <span>设为在用…</span>
            </MenuItem>
          ) : null}
          {showPauseOrResume ? (
            <MenuItem
              disabled={lockedBusy}
              tone={meta.isPaused ? 'default' : 'danger'}
              hint={meta.isPaused ? undefined : '全组迁走'}
              onClick={triggerPauseOrResume}
              data-testid={`quota-act-${meta.isPaused ? 'resume' : 'pause'}-${account.name}`}
            >
              {meta.isPaused ? <PlayCircle aria-hidden="true" /> : <PauseCircle aria-hidden="true" />}
              <span>{meta.isPaused ? '恢复参与轮换' : '停用这个号'}</span>
            </MenuItem>
          ) : null}
          {showLockOrUnlock ? (
            <MenuItem
              disabled={(!meta.isLockedToMe && !usable) || lockedBusy}
              className={meta.isLockedToMe ? undefined : 'text-warn-ink [&_svg]:text-warn-ink'}
              hint={meta.isLockedToMe ? undefined : '停自动换'}
              onClick={triggerLockOrAuto}
              data-testid={`quota-act-${meta.isLockedToMe ? 'unlock' : 'only'}-${account.name}`}
            >
              {meta.isLockedToMe ? <Unlock aria-hidden="true" /> : <Lock aria-hidden="true" />}
              <span>{meta.isLockedToMe ? '取消锁定，回到自动' : '只用这个号（锁定）'}</span>
            </MenuItem>
          ) : null}
          {ctrl.canProbe ? (
            <>
              <MenuSeparator />
              <MenuItem
                disabled={probeCooling || probingThis || lockedBusy}
                hint={probeHint}
                onClick={triggerProbe}
                data-testid={`quota-act-probe-${account.name}`}
              >
                <RefreshCw className={probingThis ? 'ui-spin' : undefined} aria-hidden="true" />
                <span>{probingThis ? '正在查额度…' : '查一下额度'}</span>
              </MenuItem>
            </>
          ) : null}
        </MenuContent>
      </Menu>
    );
  }

  return (
    <>
      <IconButton
        label={`操作 ${account.name}`}
        className="mq-pa-more size-(--hit)"
        onClick={() => setSheetOpen(true)}
        data-testid={`quota-more-${account.name}`}
      >
        <MoreHorizontal aria-hidden="true" />
      </IconButton>
      <Sheet open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent className="mq-sheet-menu" noPadding>
          <DrawerTitle className="sr-only">操作 {account.name}</DrawerTitle>
          <div className="mq-sheet-menu-body" role="menu" aria-label={`操作 ${account.name}`}>
            <div className="mq-menu-head">
              <div className="mq-menu-acct">{account.name}</div>
              {account.login ? <div className="mq-menu-email">{maskEmail(account.login)}</div> : null}
            </div>
            {ctrl.canUse ? (
              <button
                type="button"
                role="menuitem"
                className="mq-sheet-item is-primary"
                disabled={!usable || lockedBusy}
                onClick={triggerSwitch}
                data-testid={`quota-act-use-${account.name}`}
              >
                <ArrowLeftRight aria-hidden="true" />
                <span>设为在用…</span>
                {meta.status.unusableHint ? <span className="mq-menu-hint">{meta.status.unusableHint}</span> : null}
              </button>
            ) : null}
            {showPauseOrResume ? (
              <button
                type="button"
                role="menuitem"
                className={`mq-sheet-item${meta.isPaused ? '' : ' is-danger'}`}
                disabled={lockedBusy}
                onClick={triggerPauseOrResume}
                data-testid={`quota-act-${meta.isPaused ? 'resume' : 'pause'}-${account.name}`}
              >
                {meta.isPaused ? <PlayCircle aria-hidden="true" /> : <PauseCircle aria-hidden="true" />}
                <span>{meta.isPaused ? '恢复参与轮换' : '停用这个号'}</span>
                {meta.isPaused ? null : <span className="mq-menu-hint">全组迁走</span>}
              </button>
            ) : null}
            {showLockOrUnlock ? (
              <button
                type="button"
                role="menuitem"
                className={`mq-sheet-item${meta.isLockedToMe ? '' : ' is-warn'}`}
                disabled={(!meta.isLockedToMe && !usable) || lockedBusy}
                onClick={triggerLockOrAuto}
                data-testid={`quota-act-${meta.isLockedToMe ? 'unlock' : 'only'}-${account.name}`}
              >
                {meta.isLockedToMe ? <Unlock aria-hidden="true" /> : <Lock aria-hidden="true" />}
                <span>{meta.isLockedToMe ? '取消锁定，回到自动' : '只用这个号（锁定）'}</span>
                {meta.isLockedToMe ? null : <span className="mq-menu-hint">停自动换</span>}
              </button>
            ) : null}
            {ctrl.canProbe ? (
              <>
                <div className="mq-menu-sep" role="separator" />
                <button
                  type="button"
                  role="menuitem"
                  className="mq-sheet-item"
                  disabled={probeCooling || probingThis || lockedBusy}
                  onClick={triggerProbe}
                  data-testid={`quota-act-probe-${account.name}`}
                >
                  <RefreshCw className={probingThis ? 'ui-spin' : undefined} aria-hidden="true" />
                  <span>{probingThis ? '正在查额度…' : '查一下额度'}</span>
                  <span className="mq-menu-hint">{probeHint}</span>
                </button>
              </>
            ) : null}
            <Button
              variant="secondary"
              className="mt-2 h-(--hit) w-full rounded-ctl text-[14px]"
              onClick={() => setSheetOpen(false)}
            >
              取消
            </Button>
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
};

interface SwitchDialogProps {
  desktop: boolean;
  target: SwitchDialogTarget | null;
  groups: QuotaGroupOption[];
  updatedText: string;
  now: number;
  submitting: boolean;
  errorLine: string;
  onClose: () => void;
  onConfirm: (source: QuotaSource, payload: QuotaAccountPayload) => void;
}

const ALL_GROUPS_KEY = '__all__';

/** 「设为在用」确认浮层（方案 A）：选组 + 两档竖排单选卡（绿色保留容灾确认块）+ 底部防关联风控提示 */
export const SwitchAccountDialog: React.FC<SwitchDialogProps> = ({
  desktop,
  target,
  groups,
  updatedText,
  now,
  submitting,
  errorLine,
  onClose,
  onConfirm,
}) => {
  const [selectedGroup, setSelectedGroup] = useState<string>('');
  const [tier, setTier] = useState<'handoff' | 'smooth'>('handoff');

  // 仅在打开的目标账号身份变化时初始化一次选组与档位，杜绝 1 秒冷却心跳或提交重渲染重置用户选择
  const targetKey: string = target ? `${target.source.id}:${target.account.name}` : '';
  const initialGroupRef = useRef<string>('');
  initialGroupRef.current = target?.defaultGroup || groups[0]?.key || ALL_GROUPS_KEY;

  useEffect(() => {
    if (!targetKey) return;
    setSelectedGroup(initialGroupRef.current);
    setTier('handoff');
  }, [targetKey]);

  if (!target) return null;

  const { source, account } = target;
  const allKeys: string[] = groups.map((g: QuotaGroupOption) => g.key);
  const chosenKeys: string[] = selectedGroup === ALL_GROUPS_KEY
    ? allKeys
    : allKeys.includes(selectedGroup)
      ? [selectedGroup]
      : allKeys;

  const briefs = new Map(
    groups.map((g: QuotaGroupOption) => [g.key, groupQuotaBrief(source, account, g.key, now)]),
  );
  const aff = affectedTopicsForSwitch(source, account.name, chosenKeys);

  const blockedDetails: string[] = [];
  const lowWarnings: string[] = [];
  for (const key of chosenKeys) {
    const b = briefs.get(key);
    const label: string = groups.find((g: QuotaGroupOption) => g.key === key)?.label ?? key;
    if (b?.blocked) {
      const when: string = b.recoverAt ? `（${b.recoverAt} ${b.blockReason === 'cooling' ? '再查' : '恢复'}）` : '';
      const why: string = b.blockReason === 'cooling' ? '冷却中' : '额度已用完';
      blockedDetails.push(`${label}${when}${why}`);
    } else if (b?.low) {
      lowWarnings.push(`${label} 当前 ${b.text}`);
    }
  }
  const hasBlocked: boolean = blockedDetails.length > 0;
  const hasOtherUsable: boolean = groups.some((g: QuotaGroupOption) => !briefs.get(g.key)?.blocked);

  const allLabel: string = groups.length === 2 ? '两组都切' : '全部都切';
  const anyBlocked: boolean = [...briefs.values()].some((b) => b.blocked);
  const anyLow: boolean = [...briefs.values()].some((b) => b.low);
  const allSub: string = anyBlocked
    ? '含不可切组'
    : groups.length === 2
      ? '同时指定两组'
      : `同时指定 ${groups.length} 组`;

  const ctaLabel: string = submitting
    ? '切换中…'
    : hasBlocked
      ? '所选组暂不可切'
      : tier === 'handoff'
        ? (aff.count > 0 ? `确认交接强切（${aff.count} 个活跃话题）` : '确认交接强切')
        : '确认平滑切换';

  const handleConfirm = (): void => {
    if (submitting || hasBlocked) return;
    const payload: QuotaAccountPayload = {
      source: source.id,
      action: 'use',
      name: account.name,
      ...(chosenKeys.length ? { groups: chosenKeys } : {}),
      move: tier === 'handoff',
    };
    onConfirm(source, payload);
  };

  const displayLogin: string = account.login ? (desktop ? account.login : maskEmail(account.login)) : '';
  const subMeta = (
    <div className="sw-sub-meta">
      {displayLogin ? <span>{displayLogin}</span> : null}
      {displayLogin && updatedText ? <span aria-hidden="true">·</span> : null}
      {updatedText ? <span>{updatedText}</span> : null}
    </div>
  );

  const body = (
    <div className="sw-body" data-testid="quota-switch-dialog">
      {groups.length > 0 ? (
        <div className="sw-sec">
          <div className="sw-sec-lbl">
            <span>切换哪个模型组</span>
            <small>优先选未在用的可用组</small>
          </div>
          <div
            className={`sw-group-seg${groups.length === 1 ? ' is-one' : ''}`}
            role="radiogroup"
            aria-label="选择模型组"
          >
            {groups.map((g: QuotaGroupOption) => {
              const b = briefs.get(g.key);
              const on: boolean = selectedGroup === g.key;
              return (
                <button
                  key={g.key}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  disabled={submitting}
                  className={`sw-gopt${on ? ' on' : ''}${b?.blocked ? ' is-blocked' : ''}`}
                  onClick={() => setSelectedGroup(g.key)}
                  data-testid={`quota-switch-group-${g.key}`}
                >
                  <span className="sw-gopt-name">{g.label}</span>
                  <span className={`sw-gopt-meta${b?.tight ? ' is-tight' : ''}`}>{b?.text ?? '还没有读数'}</span>
                </button>
              );
            })}
            {groups.length > 1 ? (
              <button
                type="button"
                role="radio"
                aria-checked={selectedGroup === ALL_GROUPS_KEY}
                disabled={submitting}
                className={`sw-gopt${selectedGroup === ALL_GROUPS_KEY ? ' on' : ''}${anyBlocked ? ' is-blocked' : ''}`}
                onClick={() => setSelectedGroup(ALL_GROUPS_KEY)}
                data-testid="quota-switch-group-all"
              >
                <span className="sw-gopt-name">{allLabel}</span>
                <span className={`sw-gopt-meta${anyBlocked || anyLow ? ' is-tight' : ''}`}>{allSub}</span>
              </button>
            ) : null}
          </div>
          {hasBlocked ? (
            <div className="sw-target-blocked" role="status" data-testid="quota-switch-blocked">
              {hasOtherUsable
                ? `暂不可切：「${account.name}」的 ${blockedDetails.join('、')}。请改选其他可用模型组，或改用「只用这个号（锁定）」等待恢复。`
                : `暂不可切：「${account.name}」的 ${blockedDetails.join('、')}。当前没有可直接切换的组，可等恢复或改用「只用这个号（锁定）」。`}
            </div>
          ) : lowWarnings.length > 0 ? (
            <div className="sw-target-warn" role="status" data-testid="quota-switch-warn">
              注意：「{account.name}」的 {lowWarnings.join('；')}，切过去后若很快用完会自动接力到其他可用号。
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="sw-sec">
        <div className="sw-sec-lbl">
          <span>已有会话怎么处理</span>
          <small>可随时在模式条点「回到自动」</small>
        </div>
        <div className="sw-tiers" role="radiogroup" aria-label="已有会话处理方式">
          <button
            type="button"
            role="radio"
            aria-checked={tier === 'handoff'}
            disabled={submitting}
            className={`sw-tier${tier === 'handoff' ? ' on' : ''}`}
            onClick={() => setTier('handoff')}
            data-testid="quota-switch-tier-handoff"
          >
            <div className="sw-tier-hd">
              <span className="sw-radio" aria-hidden="true" />
              <span className="sw-tier-name">交接强切</span>
              <span className="sw-rec-pill">推荐</span>
            </div>
            <p className="sw-tier-desc">
              {aff.count > 0 ? (
                <>
                  把「{aff.fromLabel}」当前 <strong>{aff.count} 个活跃话题</strong>
                  （以及更早的旧会话）在下一轮自动开新会话并带上交接切到「{account.name}」。
                </>
              ) : (
                <>其他号当前没有活跃话题，将直接把该组设为「{account.name}」（更早的旧会话日后续跑时也会自动交接）。</>
              )}
            </p>
            <div className="sw-failover-keep" data-testid="quota-failover-keep">
              <ShieldCheck aria-hidden="true" />
              <span>
                <strong>保留旧号容灾</strong>：不会把「{aff.fromLabel}」全局停用，「{account.name}」用完后照常自动接力。
              </span>
            </div>
            <span className="sw-tier-cost">
              不打断在跑一轮；旧会话换新不带原缓存，多花一次本地交接上下文。
            </span>
          </button>

          <button
            type="button"
            role="radio"
            aria-checked={tier === 'smooth'}
            disabled={submitting}
            className={`sw-tier${tier === 'smooth' ? ' on' : ''}`}
            onClick={() => setTier('smooth')}
            data-testid="quota-switch-tier-smooth"
          >
            <div className="sw-tier-hd">
              <span className="sw-radio" aria-hidden="true" />
              <span className="sw-tier-name">平滑切换</span>
            </div>
            <p className="sw-tier-desc">
              {aff.count > 0 ? (
                <>
                  只让新开的话题用「{account.name}」，「{aff.fromLabel}」当前 <strong>{aff.count} 个活跃话题</strong>
                  （及其他已有会话）继续留在原号续跑。
                </>
              ) : (
                <>只把该组新会话切到「{account.name}」，已有会话继续留在原号不动。</>
              )}
            </p>
            <span className="sw-tier-cost">
              不触发会话交接、保留原缓存；想立刻停掉旧号消耗请选「交接强切」。
            </span>
          </button>
        </div>
        <p className="sw-scope" data-testid="quota-switch-scope">
          活跃话题统计范围：{ACTIVE_TOPICS_SCOPE}。
        </p>
      </div>

      <div className="sw-risk" data-testid="quota-switch-risk">
        <Info aria-hidden="true" />
        <span>
          <strong>风控提示：</strong>同机多号接力可能被谷歌关联，建议用完再换、别来回切。
        </span>
      </div>

      {errorLine ? (
        <div className="sw-error" role="alert" data-testid="quota-switch-error">
          {errorLine}
        </div>
      ) : null}
    </div>
  );

  if (desktop) {
    return (
      <Dialog open onOpenChange={(open: boolean) => { if (!open && !submitting) onClose(); }}>
        <DialogContent
          title={`把「${account.name}」设为在用`}
          description={subMeta}
          closable={!submitting}
          className="mq-switch-dialog w-[min(500px,calc(100vw-32px))]"
        >
          {body}
          <DialogFooter>
            <Button variant="secondary" disabled={submitting} onClick={onClose}>
              取消
            </Button>
            <Button
              variant="brand"
              disabled={submitting || hasBlocked}
              onClick={handleConfirm}
              data-testid="quota-switch-confirm"
            >
              {ctaLabel}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Sheet open onOpenChange={(open: boolean) => { if (!open && !submitting) onClose(); }}>
      <SheetContent
        title={`把「${account.name}」设为在用`}
        closable={false}
        className="mq-switch-sheet"
      >
        {subMeta}
        {body}
        <div className="sw-sheet-foot">
          <Button
            variant="brand"
            disabled={submitting || hasBlocked}
            onClick={handleConfirm}
            className="h-(--hit) w-full text-[14px]"
            data-testid="quota-switch-confirm"
          >
            {ctaLabel}
          </Button>
          <Button
            variant="secondary"
            disabled={submitting}
            onClick={onClose}
            className="h-(--hit) w-full text-[14px]"
          >
            取消
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
};
