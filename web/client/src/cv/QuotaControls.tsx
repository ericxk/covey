import React, { useEffect, useState } from 'react';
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
import { affectedTopicsForSwitch, groupQuotaBrief, type QuotaGroupOption } from './quota';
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
  onOpenSwitch,
  onRunAction,
}) => {
  const [sheetOpen, setSheetOpen] = useState<boolean>(false);
  const anyBusy: boolean = busyOp !== null;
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
              disabled={!usable || anyBusy}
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
              disabled={anyBusy}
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
              disabled={(!meta.isLockedToMe && !usable) || anyBusy}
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
                disabled={probeCooling || probingThis || anyBusy}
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
              {account.login ? <div className="mq-menu-email">{account.login}</div> : null}
            </div>
            {ctrl.canUse ? (
              <button
                type="button"
                role="menuitem"
                className="mq-sheet-item is-primary"
                disabled={!usable || anyBusy}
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
                disabled={anyBusy}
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
                disabled={(!meta.isLockedToMe && !usable) || anyBusy}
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
                  disabled={probeCooling || probingThis || anyBusy}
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

  useEffect(() => {
    if (!target) return;
    setSelectedGroup(target.defaultGroup || groups[0]?.key || ALL_GROUPS_KEY);
    setTier('handoff');
  }, [target, groups]);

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

  const warnings: string[] = [];
  for (const key of chosenKeys) {
    const b = briefs.get(key);
    const label: string = groups.find((g: QuotaGroupOption) => g.key === key)?.label ?? key;
    if (b?.tight) warnings.push(`${label} 当前${b.text}`);
  }

  const allLabel: string = groups.length === 2 ? '两组都切' : '全部都切';
  const allSub: string = groups.length === 2 ? '同时指定两组' : `同时指定 ${groups.length} 组`;
  const anyTight: boolean = [...briefs.values()].some((b) => b.tight);

  const ctaLabel: string = submitting
    ? '切换中…'
    : tier === 'handoff'
      ? (aff.count > 0 ? `确认交接强切（${aff.count} 个话题）` : '确认交接强切')
      : '确认平滑切换';

  const handleConfirm = (): void => {
    if (submitting) return;
    const payload: QuotaAccountPayload = {
      source: source.id,
      action: 'use',
      name: account.name,
      ...(chosenKeys.length ? { groups: chosenKeys } : {}),
      move: tier === 'handoff',
    };
    onConfirm(source, payload);
  };

  const subMeta = (
    <div className="sw-sub-meta">
      {account.login ? <span>{account.login}</span> : null}
      {account.login && updatedText ? <span aria-hidden="true">·</span> : null}
      {updatedText ? <span>{updatedText}</span> : null}
    </div>
  );

  const body = (
    <div className="sw-body" data-testid="quota-switch-dialog">
      {groups.length > 0 ? (
        <div className="sw-sec">
          <div className="sw-sec-lbl">
            <span>切换哪个模型组</span>
            <small>默认当前查看的模型组</small>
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
                  className={`sw-gopt${on ? ' on' : ''}`}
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
                className={`sw-gopt${selectedGroup === ALL_GROUPS_KEY ? ' on' : ''}`}
                onClick={() => setSelectedGroup(ALL_GROUPS_KEY)}
                data-testid="quota-switch-group-all"
              >
                <span className="sw-gopt-name">{allLabel}</span>
                <span className={`sw-gopt-meta${anyTight ? ' is-tight' : ''}`}>{allSub}</span>
              </button>
            ) : null}
          </div>
          {warnings.length > 0 ? (
            <div className="sw-target-warn" role="status" data-testid="quota-switch-warn">
              注意：「{account.name}」的 {warnings.join('；')}，切过去后若很快用完会自动接力到其他可用号。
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
                  把「{aff.fromLabel}」上挂着的 <strong>{aff.count} 个老会话</strong>
                  ，下一轮自动开新会话并带上交接切到「{account.name}」。
                </>
              ) : (
                <>当前其他号没有挂载的老会话，将直接把该组设为「{account.name}」。</>
              )}
            </p>
            <div className="sw-failover-keep" data-testid="quota-failover-keep">
              <ShieldCheck aria-hidden="true" />
              <span>
                <strong>保留旧号容灾</strong>：不会把「{aff.fromLabel}」全局停用，「{account.name}」用完后照常自动接力。
              </span>
            </div>
            <span className="sw-tier-cost">
              不打断在跑一轮；老会话换新不带原缓存，多花一次本地交接上下文。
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
                  只让新开的话题用「{account.name}」，原有的 <strong>{aff.count} 个老会话</strong>
                  继续留在「{aff.fromLabel}」原位续跑。
                </>
              ) : (
                <>只把该组新会话切到「{account.name}」，不动任何历史会话。</>
              )}
            </p>
            <span className="sw-tier-cost">
              不触发会话交接、保留原缓存；想立刻停掉旧号消耗请选「交接强切」。
            </span>
          </button>
        </div>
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
              disabled={submitting}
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
            disabled={submitting}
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
