import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeftRight,
  Bot,
  ChevronRight,
  ExternalLink,
  Eye,
  EyeOff,
  Gauge,
  Info,
  Layers,
  Lock,
  Pin,
  Plus,
  RefreshCw,
  Server,
  Wallet,
  X,
} from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import type {
  QuotaAccount,
  QuotaAccountPayload,
  QuotaData,
  QuotaPool,
  QuotaSource,
} from '@shared/api.interface';
import { newOpId, useQuota, useSettings } from '@client/src/hooks/use-workbench';
import { Button } from '@client/src/components/ui/button';
import { useOutboxOp, type OpResult, type OutboxOp } from './sendOp';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { useTick } from './ui';
import {
  avgCell,
  cellOf,
  cellToneOf,
  colsOf,
  createInFlightLock,
  groupLabelOf,
  groupNote,
  inspectionOf,
  isBudgetPairSource,
  isOpen,
  isProbeCooldownHit,
  maskEmail,
  nameOf,
  parseAccountDisplay,
  partitionFlatAccounts,
  pickDefaultSwitchGroup,
  poolBadgeOf,
  poolDisplayCols,
  probeCooldownLeft,
  readWords,
  reloginLine,
  rotatesOf,
  sharedResetOf,
  sliceStripAlerts,
  sourceAlert,
  sourceHealthOf,
  sourceInlineHints,
  sourceNotice,
  sumsOf,
  undoPayloadFor,
  usableTitle,
  type Cell,
  type GaugeTone,
  type InFlightLock,
  type LocalProbeMark,
  type ModeBarModel,
  type QuotaCol,
  type QuotaGroupOption,
} from './quota';
import {
  isQuotaSourceOld,
  selectQuotaAccountMeta,
  selectQuotaSourceControls,
  type QuotaAccountRowMeta,
  type QuotaSourceControls,
} from './quotaSelectors';
import {
  AccountActionMenu,
  SwitchAccountDialog,
  type BusyAccountOp,
  type SwitchDialogTarget,
} from './QuotaControls';
import './quota.css';
import './m/board-settings.css';

/* 设置页「账号额度」页签（方案 A：平铺节奏仪表条列，数据约定 v42/v62/v84/v109）：
 * 取消上下双表割裂，统一为 840px 单列通纸分节 + 顶部 3 秒巡检条（直达低额/告警），桌面与手机共用同构分节与微仪表槽；
 * 4 档克制水位着色（50%–99% 柔和绿、100% 满额退让、20%–49% 琥珀、<20%/用完红，严守 U8 无红底红字）；
 * 所有 pooled: false 独立来源共用通用满额收敛（100% 满额超过 3 项自动收成可展开一行）与共享重置时刻提取；
 * 完整保留多号手动切号两档确认浮层、三态模式条、行内撤销回执、单号加副号轻入口与新旧预算文案兼容。 */

const GAUGE_LAB: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '周', day: '日剩余', other: '剩余' };

interface AccountReceipt {
  tone: 'ok' | 'warn' | 'bad';
  message: string;
  sourceId?: string;
  undoPayload: QuotaAccountPayload | null;
}

interface RowActionsCtx {
  busyOp: BusyAccountOp | null;
  anyBusy: boolean;
  localProbed: Readonly<Record<string, LocalProbeMark>>;
  onOpenSwitch: (source: QuotaSource, account: QuotaAccount) => void;
  onRunAction: (source: QuotaSource, payload: QuotaAccountPayload) => void;
}

const SourceIcon: React.FC<{ source: QuotaSource; cols: readonly QuotaCol[] }> = ({ source, cols }) => {
  if (rotatesOf(source)) return <Layers size={15} aria-hidden="true" />;
  if (source.kind === 'gateway') return <Server size={15} aria-hidden="true" />;
  if (isBudgetPairSource(source, cols)) return <Wallet size={15} aria-hidden="true" />;
  if (source.pooled === false) return <Gauge size={15} aria-hidden="true" />;
  return <Bot size={15} aria-hidden="true" />;
};

const QuotaGauge: React.FC<{
  c: Cell;
  label: React.ReactNode;
  ariaName: string;
  sharedReset: string;
}> = ({ c, label, ariaName, sharedReset }) => {
  const tone: GaugeTone = cellToneOf(c);
  const numText: string = c.kind === 'none' ? '—' : c.cool ? '冷却' : c.kind === 'out' ? '用完' : `${c.pct}%`;
  const pctWidth: number = c.kind === 'bar' && (c.pct ?? 0) > 0 ? Math.max(2, Math.min(100, c.pct ?? 0)) : 0;
  const atText: string = sharedReset && c.at === sharedReset && c.kind === 'bar' ? '' : c.at;
  const subLeft: string = c.kind === 'out' && c.left ? c.left : '';
  const subDetail: string = c.detail ?? '';
  const hasFoot: boolean = Boolean(atText || subLeft || subDetail);
  const footCls: string = c.cool ? 'is-cool' : c.kind === 'out' ? 'is-out' : '';
  const barAria: string = c.cool
    ? `${ariaName} 冷却中`
    : c.kind === 'out'
      ? `${ariaName} 用完`
      : c.kind === 'none'
        ? `${ariaName} 暂缺读数`
        : c.off
          ? `${ariaName} 剩 ${c.pct}%（受限）`
          : `${ariaName} 剩 ${c.pct}%`;

  return (
    <div className="mq-gauge" title={c.title || undefined}>
      <div className="mq-g-top">
        <span className="mq-g-lab">
          {label}
          {c.off ? <span className="mq-g-off short">受限</span> : null}
        </span>
        <span className={`mq-g-num ${tone}${c.stale ? ' is-stale' : ''}`}>{numText}</span>
      </div>
      <div className="mq-track" role="img" aria-label={barAria}>
        <div
          className={`mq-fill ${tone}${c.stale ? ' is-stale' : ''}`}
          style={{ width: `${pctWidth}%` }}
        />
      </div>
      {hasFoot ? (
        <div className={`mq-g-foot ${footCls}`.trim()}>
          {atText ? (
            <span className="mq-g-at" data-testid="quota-reset-at">
              {atText}
            </span>
          ) : null}
          {subLeft || subDetail ? (
            <span className="mq-g-subs">
              {subLeft ? <span className="mq-g-sub">{subLeft}</span> : null}
              {subDetail ? <span className="mq-g-sub">{subDetail}</span> : null}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

const ModeBar: React.FC<{
  desktop: boolean;
  source: QuotaSource;
  bar: ModeBarModel;
  busy: boolean;
  onBackAuto: (source: QuotaSource) => void;
}> = ({ desktop, source, bar, busy, onBackAuto }) => {
  const backBtn = bar.canBackAuto ? (
    <Button
      variant="secondary"
      size="sm"
      disabled={busy}
      onClick={() => onBackAuto(source)}
      className={desktop
        ? bar.mode === 'locked'
          ? 'mq-back-auto text-warn-ink'
          : 'mq-back-auto'
        : bar.mode === 'locked'
          ? 'mq-back-auto h-(--hit) w-full text-[14px] text-warn-ink'
          : 'mq-back-auto h-(--hit) w-full text-[14px]'}
      data-testid={`quota-back-auto-${source.id}`}
    >
      回到自动
    </Button>
  ) : null;

  if (bar.mode === 'locked') {
    const content = (
      <>
        <Lock className="mq-mode-icon" aria-hidden="true" />
        <span className="mq-mode-badge">{bar.badge}</span>
        <span className="mq-mode-text">
          <strong>只用「{bar.only}」</strong>（已锁定全部模型组）
          <span className="mq-mode-sub"> · 额度用完不会自动换号，会停下等待恢复</span>
        </span>
      </>
    );
    return (
      <div className="mq-modebar is-locked" data-testid="quota-modebar" data-mode="locked">
        {desktop ? content : <div className="mq-mode-top">{content}</div>}
        {backBtn}
      </div>
    );
  }

  if (bar.mode === 'manual') {
    const lines = (
      <div className="mq-mode-lines">
        {bar.lines.map((line) => (
          <span key={line.groupKey} className="mq-mode-text">
            {'to' in line ? (
              <>
                <strong>{line.groupLabel}</strong> 手动指定 <strong>{line.to}</strong>
                <span className="mq-mode-sub">
                  （{line.atText ? `${line.atText} ` : ''}{line.tierText}，用完后照常自动接力）
                </span>
              </>
            ) : (
              <span className="mq-mode-sub">
                {line.groupLabel} 保持自动{line.activeName ? `（当前在用 ${line.activeName}）` : ''}
              </span>
            )}
          </span>
        ))}
      </div>
    );
    const content = (
      <>
        <Pin className="mq-mode-icon" aria-hidden="true" />
        <span className="mq-mode-badge">{bar.badge}</span>
        {lines}
      </>
    );
    return (
      <div className="mq-modebar is-manual" data-testid="quota-modebar" data-mode="manual">
        {desktop ? content : <div className="mq-mode-top">{content}</div>}
        {backBtn}
      </div>
    );
  }

  const autoContent = (
    <>
      <ArrowLeftRight className="mq-mode-icon" aria-hidden="true" />
      <span className="mq-mode-badge">{bar.badge}</span>
      <span className="mq-mode-text">
        {bar.switched ? (
          <>
            上次换号 <strong>{bar.switched.atText}</strong> {bar.switched.from} → {bar.switched.to}
            {bar.switched.why ? <span className="mq-mode-sub">（{bar.switched.why}）</span> : null}
          </>
        ) : (
          <span>{bar.ruleText}</span>
        )}
      </span>
    </>
  );
  return (
    <div className="mq-modebar is-auto" data-testid="quota-modebar" data-mode="auto">
      {desktop ? autoContent : <div className="mq-mode-top">{autoContent}</div>}
    </div>
  );
};

const dotToneOf = (dot: string): string => {
  if (dot === 'reddot') return 'critical';
  if (dot === 'amberdot') return 'warn';
  if (dot === 'dot') return 'brand';
  if (dot === 'greydot') return 'muted';
  return '';
};

const QuotaAccountRow: React.FC<{
  desktop: boolean;
  s: QuotaSource;
  a: QuotaAccount;
  cols: readonly QuotaCol[];
  sharedReset: string;
  now: number;
  sub?: boolean;
  ctrl: QuotaSourceControls;
  actCtx: RowActionsCtx;
}> = ({ desktop, s, a, cols, sharedReset, now, sub, ctrl, actCtx }) => {
  const [revealEmail, setRevealEmail] = useState<boolean>(false);
  const localMark: LocalProbeMark | undefined = actCtx.localProbed[`${s.id}:${a.name}`];
  const meta: QuotaAccountRowMeta = selectQuotaAccountMeta(s, a, now, localMark ?? 0);
  const { status, topics, updatedText, updatedStale } = meta;
  const rotates: boolean = rotatesOf(s);
  const probing: boolean = actCtx.busyOp?.sourceId === s.id
    && actCtx.busyOp.action === 'probe'
    && actCtx.busyOp.accountName === a.name;

  const hasSeparateAlias: boolean = Boolean(a.login && a.name && a.name !== a.login);
  const rawLogin: string = nameOf(a);
  const maskedLogin: string = maskEmail(rawLogin);
  const canToggleEmail: boolean = !desktop && maskedLogin !== rawLogin;
  const shownLogin: string = hasSeparateAlias
    ? (desktop || revealEmail ? (a.login ?? '') : maskEmail(a.login ?? ''))
    : '';
  const display = parseAccountDisplay(
    hasSeparateAlias ? a.name : (desktop || revealEmail ? rawLogin : maskedLogin),
  );
  const showMeta: boolean = Boolean(topics || (rotates && (updatedText || probing)));
  const dotCls: string = dotToneOf(status.dot);

  const idInner = (
    <>
      {dotCls ? (
        <span className="mq-id-dot">
          <i
            className={`mq-dot ${dotCls}`}
            aria-label={
              status.dot === 'reddot'
                ? '额度偏低、冷却或需重登'
                : status.dot === 'amberdot'
                  ? status.tag || '锁定或冷却'
                  : status.dot === 'dot'
                    ? '当前在用'
                    : status.tag || '已暂停'
            }
          />
        </span>
      ) : null}
      <div className="mq-id-body">
        <div className="mq-id-line">
          <span className="mq-alias" title={hasSeparateAlias ? `${a.name}（${a.login}）` : rawLogin}>
            {display.name}
          </span>
          {status.tag ? <span className={`mq-stag ${status.tagCls}`}>{status.tag}</span> : null}
          {!hasSeparateAlias && canToggleEmail ? (
            <span className="mq-eye" aria-hidden="true">
              {revealEmail ? <EyeOff size={13} /> : <Eye size={13} />}
            </span>
          ) : null}
        </div>
        {display.money ? <span className="mq-money">{display.money}</span> : null}
        {shownLogin ? (
          <div className="mq-login-row">
            <span className="mq-login" title={a.login}>{shownLogin}</span>
            {canToggleEmail ? (
              <span className="mq-eye" aria-hidden="true">
                {revealEmail ? <EyeOff size={13} /> : <Eye size={13} />}
              </span>
            ) : null}
          </div>
        ) : null}
        {showMeta ? (
          <div className="mq-meta">
            {topics ? (
              <span className="mq-meta-topics" title={topics.title}>
                {topics.text}
              </span>
            ) : null}
            {topics && (probing || updatedText) ? <span aria-hidden="true">·</span> : null}
            {probing ? (
              <span className="mq-meta-probing">
                <RefreshCw className="ui-spin" size={11} aria-hidden="true" />
                正在查额度…
              </span>
            ) : updatedText ? (
              <span className={updatedStale ? 'mq-meta-stale' : undefined}>{updatedText}</span>
            ) : null}
          </div>
        ) : null}
      </div>
    </>
  );

  let rightNode: React.ReactNode;
  if (status.note) {
    rightNode = (
      <div className={`mq-row-note${status.isErr ? ' is-err' : ''}`}>
        <span>{status.note}</span>
        {status.noteSub ? <small>{status.noteSub}</small> : null}
      </div>
    );
  } else if (!a.pools.length) {
    const emptyCols: readonly QuotaCol[] =
      s.pooled === false && !rotates && cols.length > 1 && !cols.includes('5h') && !cols.includes('7d') ? [cols[0]] : cols;
    rightNode = (
      <div className={`mq-gauges${emptyCols.length === 1 ? ' one' : ''}`}>
        {emptyCols.map((k: QuotaCol) => (
          <QuotaGauge
            key={k}
            c={{ kind: 'none', pct: null, at: '', stale: false, tight: false, off: false, title: '' }}
            label={GAUGE_LAB[k]}
            ariaName={GAUGE_LAB[k]}
            sharedReset=""
          />
        ))}
      </div>
    );
  } else if (a.pools.length === 1) {
    const p0: QuotaPool = a.pools[0];
    const pCols: QuotaCol[] = poolDisplayCols(s, p0, cols);
    const badge = poolBadgeOf(s, a, p0);
    const showPoolHead: boolean = rotates
      && Boolean(p0.label || p0.key)
      && (ctrl.groups.length > 1 || Boolean(badge.tag));
    const gauges = (
      <div className={`mq-gauges${pCols.length === 1 ? ' one' : ''}`}>
        {pCols.map((k: QuotaCol) => (
          <QuotaGauge
            key={k}
            c={cellOf(s, p0, k, now, a)}
            label={GAUGE_LAB[k]}
            ariaName={GAUGE_LAB[k]}
            sharedReset={sharedReset}
          />
        ))}
      </div>
    );
    rightNode = showPoolHead ? (
      <div className="mq-pools">
        <div className="mq-pool-block">
          <div className="mq-pool-lbl">
            {badge.dotMode ? (
              <i
                className={`mq-pdot${badge.dotMode === 'locked' ? ' locked' : ''}`}
                aria-label={badge.dotMode === 'locked' ? '锁定只用' : '在用'}
              />
            ) : null}
            <span>{groupLabelOf(p0.key, p0.label)}</span>
            {badge.tag ? (
              <span className={`mq-pool-tag${badge.dotMode === 'locked' ? ' locked' : ''}`}>
                {badge.tag}
              </span>
            ) : null}
          </div>
          {gauges}
        </div>
      </div>
    ) : gauges;
  } else {
    rightNode = (
      <div className="mq-pools">
        {a.pools.map((p: QuotaPool) => {
          const badge = poolBadgeOf(s, a, p);
          const pCols: QuotaCol[] = poolDisplayCols(s, p, cols);
          return (
            <div key={p.key} className="mq-pool-block">
              <div className="mq-pool-lbl">
                {badge.dotMode ? (
                  <i
                    className={`mq-pdot${badge.dotMode === 'locked' ? ' locked' : ''}`}
                    aria-label={badge.dotMode === 'locked' ? '锁定只用' : '在用'}
                  />
                ) : null}
                <span>{groupLabelOf(p.key, p.label)}</span>
                {badge.tag ? (
                  <span className={`mq-pool-tag${badge.dotMode === 'locked' ? ' locked' : ''}`}>
                    {badge.tag}
                  </span>
                ) : null}
              </div>
              <div className={`mq-gauges${pCols.length === 1 ? ' one' : ''}`}>
                {pCols.map((k: QuotaCol) => (
                  <QuotaGauge
                    key={k}
                    c={cellOf(s, p, k, now, a)}
                    label={GAUGE_LAB[k]}
                    ariaName={`${groupLabelOf(p.key, p.label)} ${GAUGE_LAB[k]}`}
                    sharedReset={sharedReset}
                  />
                ))}
              </div>
            </div>
          );
        })}
      </div>
    );
  }

  return (
    <div
      className={`mq-row${ctrl.controllable ? ' has-act' : ''}${meta.isPaused ? ' is-paused' : ''}${sub ? ' is-sub' : ''}`}
      data-testid="quota-account-row"
      data-account={a.name}
    >
      <div className="mq-id">
        {canToggleEmail ? (
          <button
            type="button"
            className="mq-id-btn"
            aria-pressed={revealEmail}
            aria-label={revealEmail ? `收起完整邮箱 ${rawLogin}` : '查看完整邮箱'}
            onClick={() => setRevealEmail((v: boolean) => !v)}
          >
            {idInner}
          </button>
        ) : idInner}
      </div>
      {rightNode}
      {ctrl.controllable ? (
        <div className="mq-act-col">
          <AccountActionMenu
            desktop={desktop}
            source={s}
            account={a}
            meta={meta}
            ctrl={ctrl}
            busyOp={actCtx.busyOp}
            anyBusy={actCtx.anyBusy}
            onOpenSwitch={actCtx.onOpenSwitch}
            onRunAction={actCtx.onRunAction}
          />
        </div>
      ) : null}
    </div>
  );
};

const QuotaSourceSection: React.FC<{
  desktop: boolean;
  s: QuotaSource;
  now: number;
  ops: readonly string[] | undefined;
  pickedOpen: boolean | undefined;
  onToggleOpen: (sourceId: string, nextOpen: boolean) => void;
  actCtx: RowActionsCtx;
  onBackAuto: (source: QuotaSource) => void;
}> = ({ desktop, s, now, ops, pickedOpen, onToggleOpen, actCtx, onBackAuto }) => {
  const [fullOpen, setFullOpen] = useState<boolean>(false);
  const [guideOpen, setGuideOpen] = useState<boolean>(false);

  const cols: QuotaCol[] = colsOf(s);
  const rotates: boolean = rotatesOf(s);
  const foldable: boolean = !rotates && s.pooled !== false;
  const open: boolean = foldable ? isOpen(s, pickedOpen) : true;
  const old: boolean = isQuotaSourceOld(s, now);
  const ctrl: QuotaSourceControls = selectQuotaSourceControls(ops, s);
  const health = sourceHealthOf(s, cols, now);
  const isAlert: boolean = health.level === 'critical' || health.level === 'error';
  const note: string = groupNote(s, open);
  const alert: string = sourceAlert(s, now);
  const notice: string = sourceNotice(s, now);
  const sharedReset: string = sharedResetOf(s, cols, now);
  const sums: boolean = foldable && sumsOf(s) && (!open || s.kind === 'gateway') && s.accounts.length > 0;
  const hints = sourceInlineHints(s, cols, now, sums);
  const { visible, foldedFull } = partitionFlatAccounts(s, cols, now);
  const budgetPair: boolean = isBudgetPairSource(s, cols);
  const inlineNoticeInFold: boolean = Boolean(
    notice && s.pooled === false && foldedFull.length > 0 && !fullOpen && notice.length <= 36,
  );
  const shownAccounts: QuotaAccount[] = s.pooled === false && !fullOpen ? visible : s.accounts;

  const titleNode = (
    <>
      <span className="mq-ico">
        <SourceIcon source={s} cols={cols} />
      </span>
      <span className="mq-sname">{s.title}</span>
    </>
  );

  return (
    <section
      className={`mq-sec${isAlert ? ' is-alert' : ''}`}
      data-testid="quota-source"
      data-source-id={s.id}
    >
      <div className="mq-sh" data-testid="quota-source-head">
        <div className="mq-sh-left">
          {foldable ? (
            <button
              type="button"
              className="mq-sh-trigger"
              aria-expanded={open}
              onClick={() => onToggleOpen(s.id, !open)}
            >
              {titleNode}
            </button>
          ) : titleNode}
          {note ? (
            <span className="mq-smeta" title={usableTitle(s) || undefined}>
              {note}
            </span>
          ) : null}
          {isAlert ? (
            <span className="mq-stag critical" title={hints.warnTitle || undefined}>
              {health.badge}
            </span>
          ) : health.level === 'warn' ? (
            <span className="mq-stag warn" title={hints.warnTitle || undefined}>
              {health.badge}
            </span>
          ) : null}
          {sharedReset ? (
            <span className="mq-sreset">{sharedReset} 重置</span>
          ) : null}
        </div>
        <div className="mq-sh-right">
          {ctrl.singleRotates ? (
            <span data-testid="quota-single-note">
              <button
                type="button"
                className="mq-fold-btn mq-single-guide-btn"
                aria-expanded={guideOpen}
                onClick={() => setGuideOpen((v: boolean) => !v)}
                data-testid="quota-single-guide-btn"
              >
                <Plus size={13} aria-hidden="true" />
                <span>{guideOpen ? '收起指引' : '怎么加副号'}</span>
              </button>
            </span>
          ) : null}
          {s.link ? (
            <a
              className="mq-link"
              href={s.link}
              target="_blank"
              rel="noopener noreferrer"
            >
              <span>运维台</span>
              <ExternalLink size={12} aria-hidden="true" />
            </a>
          ) : null}
          {foldable ? (
            <button
              type="button"
              className="mq-fold-btn"
              aria-expanded={open}
              onClick={() => onToggleOpen(s.id, !open)}
              data-testid={`quota-toggle-${s.id}`}
            >
              <ChevronRight className={`mq-chev${open ? ' open' : ''}`} aria-hidden="true" />
              <span>{open ? '收起' : '明细'}</span>
            </button>
          ) : null}
        </div>
      </div>

      {alert ? (
        <div className="mq-banner is-err" role="status" data-testid="quota-alert">
          <AlertTriangle size={14} aria-hidden="true" />
          <div className="mq-why-lines">
            {alert.split(' · ').map((part: string, i: number) => (
              <span key={i}>{part}</span>
            ))}
          </div>
        </div>
      ) : null}

      {notice && !inlineNoticeInFold ? (
        <div className="mq-banner" data-testid="quota-notice">
          <Info size={14} aria-hidden="true" />
          <span>{notice}</span>
        </div>
      ) : null}

      {ctrl.modeBar ? (
        <ModeBar
          desktop={desktop}
          source={s}
          bar={ctrl.modeBar}
          busy={actCtx.anyBusy}
          onBackAuto={onBackAuto}
        />
      ) : null}

      {ctrl.singleRotates && guideOpen ? (
        <div className="mq-banner is-guide" data-testid="quota-single-guide-body">
          <span>
            1. 终端登录副号：<code>agy-as b</code>（按提示完成 OAuth 登录）。
          </span>
          <span>
            2. 在数据目录 <code>agy-accounts.json</code> 登记 2 个及以上账号后，本页自动启用手动切号、停用与锁定。
          </span>
        </div>
      ) : null}

      {sums && !old ? (
        <div className="mq-row" data-testid="quota-avg-row">
          <div className="mq-id">
            <div className="mq-id-body">
              <div className="mq-id-line">
                <span className="mq-alias">{s.kind === 'gateway' ? '号池均值' : '账号汇总'}</span>
              </div>
              {!alert && hints.note ? (
                <span className="mq-meta" title={hints.noteTitle || undefined}>
                  {hints.note}
                </span>
              ) : null}
            </div>
          </div>
          <div className={`mq-gauges${cols.length === 1 ? ' one' : ''}`}>
            {cols.map((k: QuotaCol) => (
              <QuotaGauge
                key={k}
                c={avgCell(s, k, now)}
                label={GAUGE_LAB[k]}
                ariaName={GAUGE_LAB[k]}
                sharedReset=""
              />
            ))}
          </div>
        </div>
      ) : null}

      {open ? (
        budgetPair ? (
          <div className="mq-dual-row" data-testid="quota-dual-row">
            {s.accounts.map((a: QuotaAccount, i: number) => {
              const p0: QuotaPool | undefined = a.pools[0];
              const col: QuotaCol = p0 ? poolDisplayCols(s, p0, cols)[0] : cols[0];
              const cell: Cell = p0
                ? cellOf(s, p0, col, now, a)
                : { kind: 'none', pct: null, at: '', stale: false, tight: false, off: false, title: '' };
              const disp = parseAccountDisplay(a.name);
              const labelNode = (
                <>
                  <strong>{disp.name}</strong>
                  {disp.money ? <span> · {disp.money}</span> : null}
                </>
              );
              return (
                <QuotaGauge
                  key={`${a.name}:${i}`}
                  c={cell}
                  label={labelNode}
                  ariaName={a.name}
                  sharedReset={sharedReset}
                />
              );
            })}
          </div>
        ) : (
          <>
            {shownAccounts.map((a: QuotaAccount, i: number) => (
              <QuotaAccountRow
                key={`${a.name}:${i}`}
                desktop={desktop}
                s={s}
                a={a}
                cols={cols}
                sharedReset={sharedReset}
                now={now}
                sub={foldable}
                ctrl={ctrl}
                actCtx={actCtx}
              />
            ))}
            {s.pooled === false && foldedFull.length > 0 ? (
              <button
                type="button"
                className="mq-full-fold"
                aria-expanded={fullOpen}
                onClick={() => setFullOpen((v: boolean) => !v)}
                data-testid={`quota-full-fold-${s.id}`}
              >
                <span className="mq-full-l">
                  <ChevronRight className={`mq-chev${fullOpen ? ' open' : ''}`} aria-hidden="true" />
                  <span>
                    {fullOpen
                      ? '收起满额项'
                      : visible.length > 0
                        ? `其余 ${foldedFull.length} 项均满额 100%`
                        : `全部 ${foldedFull.length} 项均满额 100%`}
                    {inlineNoticeInFold ? (
                      <span data-testid="quota-notice"> · {notice}</span>
                    ) : null}
                  </span>
                </span>
                <span className="mq-full-chips">
                  {fullOpen
                    ? visible.length > 0
                      ? '仅看已消耗'
                      : '收起'
                    : `展开全部 ${s.accounts.length} 项`}
                </span>
              </button>
            ) : null}
          </>
        )
      ) : null}
    </section>
  );
};

export const QuotaPanel: React.FC = () => {
  const q = useQuota();
  const settingsQ = useSettings();
  const ops: readonly string[] | undefined = settingsQ.data?.data?.ops;
  const desktop: boolean = useIsDesktop();
  const [fastTick, setFastTick] = useState<boolean>(false);
  const now: number = useTick(fastTick ? 1000 : 30000);
  const refresh: OutboxOp = useOutboxOp('quota:refresh');
  const accountOp: OutboxOp = useOutboxOp('quota:account');

  const lockRef = useRef<InFlightLock | null>(null);
  if (!lockRef.current) lockRef.current = createInFlightLock();

  const [busyOp, setBusyOp] = useState<BusyAccountOp | null>(null);
  const [localProbed, setLocalProbed] = useState<Record<string, LocalProbeMark>>({});
  const [receipt, setReceipt] = useState<AccountReceipt | null>(null);
  const [switchTarget, setSwitchTarget] = useState<SwitchDialogTarget | null>(null);
  const [dialogErr, setDialogErr] = useState<string>('');
  const [expandedMap, setExpandedMap] = useState<Record<string, boolean>>({});
  const [stripExpanded, setStripExpanded] = useState<boolean>(false);

  const d: QuotaData | undefined = q.data?.data;

  // 有单号探测冷却进行中时切 1 秒时钟；服务端推回新版 probed_at 或冷却过期时自动清理本地占位
  useEffect(() => {
    if (!d) {
      setFastTick(false);
      return;
    }
    const cooling: boolean = d.sources.some((s: QuotaSource) =>
      s.accounts.some((a: QuotaAccount) => probeCooldownLeft(a, now, localProbed[`${s.id}:${a.name}`] ?? 0) > 0),
    );
    setFastTick(cooling);
    if (Object.keys(localProbed).length > 0) {
      setLocalProbed((prev: Record<string, LocalProbeMark>) => {
        let changed = false;
        const next: Record<string, LocalProbeMark> = {};
        for (const [key, mark] of Object.entries(prev)) {
          const [sid, ...rest] = key.split(':');
          const aname: string = rest.join(':');
          const acc: QuotaAccount | undefined = d.sources
            .find((s: QuotaSource) => s.id === sid)
            ?.accounts.find((a: QuotaAccount) => a.name === aname);
          const serverAt: number = typeof acc?.probed_at === 'number' && Number.isFinite(acc.probed_at) ? acc.probed_at : 0;
          const serverUpdated: boolean = serverAt > mark.prevServerProbedAt;
          const expired: boolean = now - mark.at >= 120;
          if (!acc || serverUpdated || expired) {
            changed = true;
          } else {
            next[key] = mark;
          }
        }
        return changed ? next : prev;
      });
    }
  }, [d, now, localProbed]);

  const liveSwitchSource: QuotaSource | undefined = useMemo(
    () => (switchTarget && d
      ? d.sources.find((s: QuotaSource) => s.id === switchTarget.source.id) ?? switchTarget.source
      : switchTarget?.source),
    [d, switchTarget],
  );
  const liveSwitchAccount: QuotaAccount | undefined = useMemo(
    () => (switchTarget && liveSwitchSource
      ? liveSwitchSource.accounts.find((a: QuotaAccount) => a.name === switchTarget.account.name) ?? switchTarget.account
      : switchTarget?.account),
    [liveSwitchSource, switchTarget],
  );
  const liveSwitchCtrl: QuotaSourceControls | null = useMemo(
    () => (liveSwitchSource ? selectQuotaSourceControls(ops, liveSwitchSource) : null),
    [ops, liveSwitchSource],
  );
  const switchDialogTarget: SwitchDialogTarget | null = useMemo(
    () => (switchTarget && liveSwitchSource && liveSwitchAccount
      ? { source: liveSwitchSource, account: liveSwitchAccount, defaultGroup: switchTarget.defaultGroup }
      : null),
    [switchTarget, liveSwitchSource, liveSwitchAccount],
  );
  const switchDialogGroups: QuotaGroupOption[] = useMemo(
    () => liveSwitchCtrl?.groups ?? [],
    [liveSwitchCtrl],
  );

  if (!d) {
    if (q.isLoading) {
      return (
        <div className="mq-page">
          <div className="mq-skel-wrap" aria-busy="true" aria-label="正在加载额度">
            <div className="mq-skel-card">
              <div className="mq-skel-bar w40" />
              <div className="mq-skel-row">
                <div className="mq-skel-bar h32" />
                <div className="mq-skel-bar h32" />
              </div>
            </div>
            <div className="mq-skel-card">
              <div className="mq-skel-bar w30" />
              <div className="mq-skel-bar h32" />
            </div>
          </div>
        </div>
      );
    }
    return (
      <div className="mq-page">
        <div className="mq-empty">
          <p className="st-faint">
            {q.isError ? '加载额度失败，30 秒后自动重试' : '额度数据还没同步过来'}
          </p>
          {q.isError ? (
            <button type="button" className="mq-refresh-btn" onClick={() => void q.refetch()}>
              <RefreshCw size={13} aria-hidden="true" />
              <span>立即重试</span>
            </button>
          ) : null}
        </div>
      </div>
    );
  }

  const refreshBusy: boolean = refresh.busy || d.refresh.busy;
  const opBusy: boolean = busyOp !== null || accountOp.busy;
  const anyBusy: boolean = opBusy || refreshBusy;

  const runAccountOp = (
    source: QuotaSource,
    payload: QuotaAccountPayload,
    opts: { fromDialog?: boolean; isUndo?: boolean } = {},
  ): void => {
    void lockRef.current?.run(async () => {
      if (accountOp.busy || refreshBusy) return;
      const ctrl: QuotaSourceControls = selectQuotaSourceControls(ops, source);
      if (!ctrl.actions.includes(payload.action)) return;
      const undoPayload: QuotaAccountPayload | null = opts.isUndo
        ? null
        : undoPayloadFor(source, payload, ctrl.actions);
      const prevServerProbedAt: number = payload.action === 'probe' && payload.name
        ? (source.accounts.find((a: QuotaAccount) => a.name === payload.name)?.probed_at ?? 0)
        : 0;
      setBusyOp({ sourceId: source.id, action: payload.action, accountName: payload.name });
      if (opts.fromDialog) setDialogErr('');
      refresh.reset();
      try {
        const res: OpResult = await accountOp.run({
          op_id: newOpId(),
          kind: 'quota_account',
          payload: payload as unknown as Record<string, unknown>,
        });
        if (res.phase === 'done') {
          if (res.settled) await res.settled.catch(() => false);
          if (payload.action === 'probe' && payload.name) {
            const key = `${source.id}:${payload.name}`;
            if (isProbeCooldownHit(res.message)) {
              setLocalProbed((prev: Record<string, LocalProbeMark>) => {
                if (!(key in prev)) return prev;
                const next: Record<string, LocalProbeMark> = { ...prev };
                delete next[key];
                return next;
              });
            } else {
              setLocalProbed((prev: Record<string, LocalProbeMark>) => ({
                ...prev,
                [key]: { at: Date.now() / 1000, prevServerProbedAt },
              }));
            }
          }
          if (opts.fromDialog) setSwitchTarget(null);
          const tone: 'ok' | 'warn' = payload.action === 'pause' || payload.action === 'only' ? 'warn' : 'ok';
          setReceipt({
            tone,
            message: opWords('done', res.message),
            sourceId: source.id,
            undoPayload,
          });
        } else if (res.phase === 'timeout') {
          if (opts.fromDialog) setSwitchTarget(null);
          setReceipt({
            tone: 'warn',
            message: AWAITING_CONFIRM_WORD,
            undoPayload: null,
          });
        } else {
          const line: string = opWords(res.phase, res.message);
          if (opts.fromDialog) {
            setDialogErr(line);
          } else {
            setReceipt({ tone: 'bad', message: line, undoPayload: null });
          }
        }
      } finally {
        setBusyOp(null);
      }
    });
  };

  const handleOpenSwitch = (source: QuotaSource, account: QuotaAccount): void => {
    const ctrl: QuotaSourceControls = selectQuotaSourceControls(ops, source);
    const defaultGroup: string = pickDefaultSwitchGroup(source, account, ctrl.groups, now);
    setDialogErr('');
    setSwitchTarget({ source, account, defaultGroup });
  };

  const handleBackAuto = (source: QuotaSource): void => {
    runAccountOp(source, { source: source.id, action: 'auto' });
  };

  const triggerRefresh = (): void => {
    if (anyBusy) return;
    setReceipt(null);
    void refresh.run({ op_id: newOpId(), kind: 'quota_refresh', payload: {} });
  };

  const jumpToSource = (sourceId: string): void => {
    setExpandedMap((prev: Record<string, boolean>) => ({ ...prev, [sourceId]: true }));
    window.requestAnimationFrame(() => {
      const target = document.querySelector(`[data-source-id="${CSS.escape(sourceId)}"]`);
      if (target) {
        const reduced: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
        target.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'nearest' });
      }
    });
  };

  const actCtx: RowActionsCtx = {
    busyOp,
    anyBusy,
    localProbed,
    onOpenSwitch: handleOpenSwitch,
    onRunAction: (src: QuotaSource, payload: QuotaAccountPayload) => runAccountOp(src, payload),
  };

  const said: string = refresh.line;
  const bad: boolean = refresh.phase === 'failed' || refresh.phase === 'unsent';
  const busy: boolean = anyBusy;
  const relogin: string = reloginLine(d);
  const read: string = readWords(d);
  const inspect = inspectionOf(d, now);

  const liveSwitchMeta: QuotaAccountRowMeta | null = liveSwitchSource && liveSwitchAccount
    ? selectQuotaAccountMeta(
        liveSwitchSource,
        liveSwitchAccount,
        now,
        localProbed[`${liveSwitchSource.id}:${liveSwitchAccount.name}`] ?? 0,
      )
    : null;

  const liveUndoSource: QuotaSource | undefined = receipt?.sourceId && receipt.undoPayload
    ? d.sources.find((s: QuotaSource) => s.id === receipt.sourceId)
    : undefined;
  const canUndoReceipt: boolean = Boolean(
    liveUndoSource
    && receipt?.undoPayload
    && selectQuotaSourceControls(ops, liveUndoSource).actions.includes(receipt.undoPayload.action),
  );

  return (
    <div className="mq-page">
      <div className="mq-top mq-bar">
        <span className="mq-desc">各来源当前窗口剩余额度，满额项自动收敛</span>
        <span className="upd">
          {read ? <span title="最近一次读数">{read}</span> : null}
          <button
            type="button"
            className="mq-refresh-btn"
            disabled={busy}
            title="立即重新拉取各来源额度（5 分钟内最多查询一次）"
            onClick={triggerRefresh}
            data-testid="quota-refresh-btn"
          >
            <RefreshCw size={13} className={refreshBusy ? 'ui-spin' : undefined} aria-hidden="true" />
            <span>{refreshBusy ? '读取中…' : '刷新'}</span>
          </button>
        </span>
      </div>

      {receipt ? (
        <div
          className={`mq-receipt ${receipt.tone}`}
          role={receipt.tone === 'bad' ? 'alert' : 'status'}
          data-testid="quota-receipt"
        >
          <span className="mq-receipt-msg">{receipt.message}</span>
          {canUndoReceipt && liveUndoSource && receipt.undoPayload ? (
            <button
              type="button"
              className="mq-receipt-undo"
              disabled={anyBusy}
              onClick={() => {
                if (liveUndoSource && receipt.undoPayload) {
                  runAccountOp(liveUndoSource, receipt.undoPayload, { isUndo: true });
                }
              }}
              data-testid="quota-receipt-undo"
            >
              撤销
            </button>
          ) : null}
          <button
            type="button"
            className="mq-receipt-close"
            aria-label="关闭提示"
            onClick={() => setReceipt(null)}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      ) : said ? (
        <div className={`st-rc${bad ? ' bad' : ''}`} role={bad ? 'alert' : 'status'}>{said}</div>
      ) : null}

      {relogin ? (
        <div className="mq-alert" role="alert" data-testid="quota-relogin-bar">
          <i aria-hidden="true" />
          <span>
            <strong>需要处理：</strong>
            {relogin}
          </span>
        </div>
      ) : null}

      {!d.sources.length ? (
        <div className="mq-empty" data-testid="quota-empty">
          <h3>还没有配置额度来源</h3>
          <p>
            登录本机 Codex、配置 Antigravity 多账号，或在插件中启用预算、模型额度或个人网关后，各窗口剩余额度会自动同步到这里。
          </p>
          <button type="button" className="mq-refresh-btn" disabled={busy} onClick={triggerRefresh}>
            <RefreshCw size={13} className={refreshBusy ? 'ui-spin' : undefined} aria-hidden="true" />
            <span>立即检测</span>
          </button>
        </div>
      ) : (
        <>
          <div
            className={`mq-strip${inspect.tone === 'alert' ? ' has-alert' : inspect.tone === 'warn' ? ' has-warn' : ''}`}
            data-testid="quota-inspect-strip"
          >
            <div className="mq-strip-left">
              <span
                className={`mq-dot${inspect.tone === 'alert' ? ' critical' : inspect.tone === 'warn' ? ' warn' : ''}`}
                aria-hidden="true"
              />
              {inspect.alerts.length > 0 ? (
                <>
                  <span>
                    {inspect.tone === 'alert' ? '需关注' : '需留意'}{' '}
                    <strong>{inspect.alerts.length} 项</strong>
                  </span>
                  {(() => {
                    const stripAlerts = sliceStripAlerts(inspect.alerts, stripExpanded);
                    return (
                      <>
                        {stripAlerts.shown.map((item) => (
                          <button
                            key={item.sourceId}
                            type="button"
                            className={`mq-strip-jump${item.level === 'warn' ? ' is-warn' : ''}`}
                            title={`${item.title}（${item.badge}）`}
                            onClick={() => jumpToSource(item.sourceId)}
                            data-testid={`quota-jump-${item.sourceId}`}
                          >
                            <span>{item.title}</span>
                            <em>{item.badge}</em>
                          </button>
                        ))}
                        {stripAlerts.expandable ? (
                          <button
                            type="button"
                            className="mq-strip-more"
                            aria-expanded={stripExpanded}
                            title={
                              stripExpanded
                                ? '收起其余告警来源'
                                : `展开其余 ${stripAlerts.hidden.length} 项：${stripAlerts.hidden.map((x) => `${x.title}（${x.badge}）`).join('、')}`
                            }
                            onClick={() => setStripExpanded((v: boolean) => !v)}
                            data-testid="quota-strip-more"
                          >
                            {stripExpanded ? '收起' : `+${stripAlerts.hidden.length} 项`}
                          </button>
                        ) : null}
                      </>
                    );
                  })()}
                </>
              ) : (
                <span>全部 {d.sources.length} 个额度来源状态充裕，没有偏紧窗口</span>
              )}
            </div>
            {inspect.activeSummary || inspect.budgetSummary ? (
              <div className="mq-strip-meta">
                {inspect.activeSummary ? <span><b>{inspect.activeSummary}</b></span> : null}
                {inspect.budgetSummary ? <span><b>{inspect.budgetSummary}</b></span> : null}
              </div>
            ) : null}
          </div>

          <div className="mq-list">
            {d.sources.map((s: QuotaSource) => (
              <QuotaSourceSection
                key={s.id}
                desktop={desktop}
                s={s}
                now={now}
                ops={ops}
                pickedOpen={expandedMap[s.id]}
                onToggleOpen={(id: string, nextOpen: boolean) =>
                  setExpandedMap((prev: Record<string, boolean>) => ({ ...prev, [id]: nextOpen }))
                }
                actCtx={actCtx}
                onBackAuto={handleBackAuto}
              />
            ))}
          </div>
        </>
      )}

      <SwitchAccountDialog
        desktop={desktop}
        target={switchDialogTarget}
        groups={switchDialogGroups}
        updatedText={liveSwitchMeta?.updatedText ?? ''}
        now={now}
        submitting={busyOp?.action === 'use' || (accountOp.busy && switchDialogTarget !== null)}
        errorLine={dialogErr}
        onClose={() => {
          setDialogErr('');
          setSwitchTarget(null);
        }}
        onConfirm={(src: QuotaSource, payload: QuotaAccountPayload) => runAccountOp(src, payload, { fromDialog: true })}
      />
    </div>
  );
};
