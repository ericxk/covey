import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeftRight,
  ChevronRight,
  ExternalLink,
  Eye,
  EyeOff,
  Lock,
  Pin,
  RefreshCw,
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
  COL_HEAD,
  avgCell,
  cellOf,
  createInFlightLock,
  groupLabelOf,
  groupNote,
  isOpen,
  isProbeCooldownHit,
  maskEmail,
  nameOf,
  pickDefaultSwitchGroup,
  poolBadgeOf,
  probeCooldownLeft,
  readWords,
  reloginLine,
  rotatesOf,
  sourceAlert,
  sourceInlineHints,
  sourceNotice,
  sourceWarn,
  sumsOf,
  tablesOf,
  undoPayloadFor,
  usableTitle,
  type Cell,
  type InFlightLock,
  type LocalProbeMark,
  type ModeBarModel,
  type QuotaCol,
  type QuotaGroupOption,
  type QuotaTable,
} from './quota';
import {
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

/* 设置页「账号额度」页签（方案 A 紧致同表整合，数据约定 v42/v62/v84/v109）：
 * 桌面端沿用通纸单表（账号｜5 小时剩余｜周剩余｜操作），只有日窗口的来源另起一张表（账号｜日剩余）。
 * 轮换账号池（rotatesOf）配了 2 个及以上号且后端支持 quota_account 时，在组上方展示三态模式条，
 * 账号行尾常驻「⋯」菜单（设为在用两档确认浮层、停用/恢复、只用锁定、2 分钟冷却单号探测），并支持行内回执与撤销；
 * 仅 1 个号时隐藏模式条与菜单、底部给精简加号指引；只读网关与 Codex 保持纯只读，无菜单与模式条。 */

/** 表头的悬停：一格的数和来源那一行的平均怎么来的 */
const HEAD_TITLE: string =
  '各账号当前窗口剩余额度；同名多窗口取最小值。\n' +
  '不可用账号灰色显示，分组均值按 0 计入。';

const LAB: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '周', day: '日' };
const MLAB: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '7 天', day: '日' };

interface AccountReceipt {
  tone: 'ok' | 'warn' | 'bad';
  message: string;
  sourceId?: string;
  undoPayload: QuotaAccountPayload | null;
}

const Bar: React.FC<{ c: Cell }> = ({ c }) => {
  if (c.kind === 'none') return null;
  const cls: string = c.kind === 'out' ? ' out' : c.tight ? ' tight' : '';
  const label: string = c.cool
    ? '冷却中'
    : c.kind === 'out'
      ? '用完'
      : c.off
        ? `剩 ${c.pct}%（受限）`
        : `剩 ${c.pct}%`;
  return (
    <span className={`qb${cls}${c.off ? ' off' : ''}${c.stale ? ' stale' : ''}`} role="img" aria-label={label}>
      <i style={{ width: `${c.pct ?? 0}%` }} />
    </span>
  );
};

const CellView: React.FC<{
  c: Cell;
  lab: string;
  pool?: string;
  dotMode?: '' | 'active' | 'locked';
  poolTag?: '' | '锁定' | '手动';
}> = ({ c, lab, pool, dotMode = '', poolTag = '' }) => {
  const numText: string = c.kind === 'none' ? '—' : c.cool ? '冷却' : c.kind === 'out' ? '用完' : `${c.pct}%`;
  const cls: string = [
    'mq-c',
    c.cool ? 'cool' : c.kind === 'out' ? 'out' : c.tight ? 'tight' : '',
    c.stale ? 'stale' : '',
    c.off ? 'off' : '',
    c.kind === 'none' ? 'none' : '',
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <div className={cls} title={c.title || undefined}>
      {pool ? (
        <span className="pool">
          {dotMode ? (
            <i
              className={`mq-pdot${dotMode === 'locked' ? ' locked' : ''}`}
              aria-label={dotMode === 'locked' ? '锁定只用' : '在用'}
              title={dotMode === 'locked' ? '当前已锁定只用此账号' : '当前正在使用此模型池'}
            />
          ) : null}
          {pool}
          {poolTag ? <span className={`mq-pool-tag${dotMode === 'locked' ? ' locked' : ''}`}>{poolTag}</span> : null}
        </span>
      ) : null}
      <span className="lab">{lab}</span>
      <span className="n">{numText}</span>
      <span className="b"><Bar c={c} /></span>
      <span className="t">
        {c.off ? <em className="mq-off short">受限</em> : null}
        {c.at}
        {c.kind === 'out' && c.left ? <small className="mq-left">{c.left}</small> : null}
      </span>
    </div>
  );
};

/** 一个号在一列里的格子：一个池一格（多组轮换池下的单池号也带池名与短标），两个池同一格上下两行（状态点与手动/锁定标仅画在第一列防重复） */
const Cells: React.FC<{
  s: QuotaSource;
  a: QuotaAccount;
  kind: QuotaCol;
  now: number;
  markPool: boolean;
  multiGroup: boolean;
}> = ({
  s,
  a,
  kind,
  now,
  markPool,
  multiGroup,
}) => {
  const lab: string = LAB[kind];
  if (!a.pools.length) return <div className="mq-c none"><span className="lab">{lab}</span><span className="n">—</span></div>;
  if (a.pools.length === 1) {
    const p0: QuotaPool = a.pools[0];
    const showPool: boolean = rotatesOf(s) && Boolean(p0.label || p0.key) && (multiGroup || Boolean(poolBadgeOf(s, a, p0).tag));
    const badge = showPool && markPool ? poolBadgeOf(s, a, p0) : { dotMode: '' as const, tag: '' as const };
    return (
      <CellView
        c={cellOf(s, a.pools[0], kind, now, a)}
        lab={lab}
        pool={showPool ? groupLabelOf(p0.key, p0.label) : undefined}
        dotMode={badge.dotMode}
        poolTag={badge.tag}
      />
    );
  }
  return (
    <div className="mq-two">
      {a.pools.map((p: QuotaPool) => {
        const badge = markPool ? poolBadgeOf(s, a, p) : { dotMode: '' as const, tag: '' as const };
        return (
          <CellView
            key={p.key}
            c={cellOf(s, p, kind, now, a)}
            lab={lab}
            pool={groupLabelOf(p.key, p.label)}
            dotMode={badge.dotMode}
            poolTag={badge.tag}
          />
        );
      })}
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

const SingleAccountNote: React.FC = () => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <div className="mq-single-note" data-testid="quota-single-note">
      <span>当前仅配置 1 个 Antigravity 账号，配置 2 个及以上后自动启用手动切号与用完接力。</span>
      <button
        type="button"
        className="mq-single-guide-btn"
        aria-expanded={open}
        onClick={() => setOpen((v: boolean) => !v)}
        data-testid="quota-single-guide-btn"
      >
        {open ? '收起指引' : '怎么加副号'}
      </button>
      {open ? (
        <div className="mq-single-guide-body" data-testid="quota-single-guide-body">
          1. 终端登录副号：<code>agy-as b</code>（按提示完成 OAuth 登录）。
          <br />
          2. 在数据目录 <code>agy-accounts.json</code> 登记两个及以上账号后，本页将自动出现手动切号、停用与锁定入口。
        </div>
      ) : null}
    </div>
  );
};

interface RowActionsCtx {
  busyOp: BusyAccountOp | null;
  anyBusy: boolean;
  localProbed: Readonly<Record<string, LocalProbeMark>>;
  onOpenSwitch: (source: QuotaSource, account: QuotaAccount) => void;
  onRunAction: (source: QuotaSource, payload: QuotaAccountPayload) => void;
}

const AccountRow: React.FC<{
  s: QuotaSource;
  a: QuotaAccount;
  cols: QuotaCol[];
  now: number;
  sub?: boolean;
  hasActCol: boolean;
  ctrl: QuotaSourceControls;
  actCtx: RowActionsCtx;
}> = ({ s, a, cols, now, sub, hasActCol, ctrl, actCtx }) => {
  const localMark: LocalProbeMark | undefined = actCtx.localProbed[`${s.id}:${a.name}`];
  const meta: QuotaAccountRowMeta = selectQuotaAccountMeta(s, a, now, localMark ?? 0);
  const { status, topics, updatedText, updatedStale } = meta;
  const rotates: boolean = rotatesOf(s);
  const probing: boolean = actCtx.busyOp?.sourceId === s.id && actCtx.busyOp.action === 'probe' && actCtx.busyOp.accountName === a.name;
  const showAlias: boolean = Boolean(a.login && a.name && a.name !== a.login);
  const showMeta: boolean = Boolean(topics || (rotates && (updatedText || probing)));

  return (
    <div
      className={`mq-row${sub ? ' mq-sub' : ''}${status.note ? ' login' : ''}${meta.isPaused ? ' is-paused' : ''}`}
      data-testid="quota-account-row"
      data-account={a.name}
    >
      <div className="mq-name">
        <span className="mq-dot-slot">
          <i
            className={status.dot || 'nodot'}
            aria-label={
              status.dot === 'reddot'
                ? '额度偏低、冷却或需重登'
                : status.dot === 'amberdot'
                  ? status.tag || '锁定或冷却'
                  : status.dot === 'dot'
                    ? '当前在用'
                    : undefined
            }
            title={
              status.dot === 'reddot'
                ? '这个号额度偏低、在冷却，或要重新登录'
                : status.dot === 'amberdot'
                  ? status.tag || '锁定只用或冷却中'
                  : status.dot === 'dot'
                    ? '当前在用这个号'
                    : undefined
            }
          />
        </span>
        <div className="mq-acct" title={showAlias ? `${a.name}（${a.login}）` : nameOf(a)}>
          <div className="mq-acct-head">
            <span className="mq-alias">{showAlias ? a.name : nameOf(a)}</span>
            {status.tag ? <span className={`mq-stag ${status.tagCls}`}>{status.tag}</span> : null}
          </div>
          {showAlias ? <small className="mq-login">{a.login}</small> : null}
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
      </div>
      {status.note ? (
        <div className={`mq-row-note${status.isErr ? ' is-err' : ''}`}>
          <span>{status.note}</span>
          {status.noteSub ? <small>{status.noteSub}</small> : null}
        </div>
      ) : (
        cols.map((k: QuotaCol, idx: number) => (
          <Cells key={k} s={s} a={a} kind={k} now={now} markPool={idx === 0} multiGroup={ctrl.groups.length > 1} />
        ))
      )}
      {hasActCol ? (
        <div className="mq-act-col" aria-hidden={ctrl.controllable ? undefined : true}>
          {ctrl.controllable ? (
            <AccountActionMenu
              desktop
              source={s}
              account={a}
              meta={meta}
              ctrl={ctrl}
              busyOp={actCtx.busyOp}
              anyBusy={actCtx.anyBusy}
              onOpenSwitch={actCtx.onOpenSwitch}
              onRunAction={actCtx.onRunAction}
            />
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

/* ---------- 手机 ---------- */
const Meter: React.FC<{ c: Cell; kind: QuotaCol }> = ({ c, kind }) => {
  const numText: string = c.kind === 'none' ? '—' : c.cool ? '冷却' : c.kind === 'out' ? '用完' : `${c.pct}%`;
  const hasExtra: boolean = Boolean(c.off || (c.kind === 'out' && c.left));
  const cls: string = [
    'mq-m',
    c.cool ? 'cool' : c.kind === 'out' ? 'out' : c.tight ? 'tight' : '',
    c.stale ? 'stale' : '',
    c.off ? 'off' : '',
    c.kind === 'none' ? 'none' : '',
    hasExtra ? 'has-sub' : '',
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <div className={cls} title={c.title || undefined}>
      <span className="lab">{MLAB[kind]}</span>
      <span className="b">{c.kind === 'none' ? <span className="qb" /> : <Bar c={c} />}</span>
      <span className="n">{numText}</span>
      <span className="t">
        {c.off ? <span className="mq-t-seg">受限</span> : null}
        {c.at ? <span className="mq-t-seg">{c.at}</span> : null}
        {c.kind === 'out' && c.left ? <span className="mq-left">{c.left}</span> : null}
      </span>
    </div>
  );
};

const PhoneAccount: React.FC<{
  s: QuotaSource;
  a: QuotaAccount;
  cols: QuotaCol[];
  now: number;
  ctrl: QuotaSourceControls;
  actCtx: RowActionsCtx;
}> = ({ s, a, cols, now, ctrl, actCtx }) => {
  const [full, setFull] = useState<boolean>(false);
  const localMark: LocalProbeMark | undefined = actCtx.localProbed[`${s.id}:${a.name}`];
  const meta: QuotaAccountRowMeta = selectQuotaAccountMeta(s, a, now, localMark ?? 0);
  const { status, topics, updatedText, updatedStale } = meta;
  const rotates: boolean = rotatesOf(s);
  const probing: boolean = actCtx.busyOp?.sourceId === s.id && actCtx.busyOp.action === 'probe' && actCtx.busyOp.accountName === a.name;
  const login: string = nameOf(a);
  const masked: string = maskEmail(login);
  const alias: string = a.login && a.name && a.name !== a.login ? a.name : '';
  const canToggleEmail: boolean = masked !== login;
  const showMeta: boolean = Boolean(topics || (rotates && (updatedText || probing)));

  const headContent: React.ReactNode = (
    <>
      {status.dot ? (
        <span className="mq-dot-slot">
          <i className={status.dot} aria-label={status.tag || (status.dot === 'reddot' ? '额度偏低或冷却' : '当前在用')} />
        </span>
      ) : null}
      <span className="mq-pn-main">
        <span className="mq-pn-line1">
          <span className="mq-alias">{alias || (full ? login : masked)}</span>
          {status.tag ? <span className={`mq-stag ${status.tagCls}`}>{status.tag}</span> : null}
        </span>
        {alias ? <span className="mq-login">{full ? login : masked}</span> : null}
      </span>
    </>
  );

  return (
    <div className={`mq-pa${meta.isPaused ? ' is-paused' : ''}`} data-testid="quota-account" data-account={a.name}>
      <div className="mq-pa-head">
        {canToggleEmail ? (
          <button
            type="button"
            className="mq-pn"
            aria-pressed={full}
            aria-label={full ? `收起完整账号 ${login}` : '看完整账号'}
            onClick={() => setFull(!full)}
          >
            {headContent}
            <span className="mq-pn-eye" aria-hidden="true">
              {full ? <EyeOff size={15} /> : <Eye size={15} />}
            </span>
          </button>
        ) : (
          <div className="mq-pn">{headContent}</div>
        )}
        {ctrl.controllable ? (
          <AccountActionMenu
            desktop={false}
            source={s}
            account={a}
            meta={meta}
            ctrl={ctrl}
            busyOp={actCtx.busyOp}
            anyBusy={actCtx.anyBusy}
            onOpenSwitch={actCtx.onOpenSwitch}
            onRunAction={actCtx.onRunAction}
          />
        ) : null}
      </div>

      {showMeta ? (
        <div className="mq-pa-meta">
          {topics ? <span className="mq-meta-topics" title={topics.title}>{topics.text}</span> : null}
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

      {status.note ? (
        <p className={`mq-pmsg${status.isErr ? ' is-err' : ''}`}>
          {status.note}
          {status.noteSub ? ` · ${status.noteSub}` : ''}
        </p>
      ) : (
        (a.pools.length ? a.pools : [null]).map((p: QuotaPool | null) => {
          const badge = p ? poolBadgeOf(s, a, p) : { dotMode: '' as const, tag: '' as const };
          const showPoolHead: boolean = Boolean(
            p && (a.pools.length > 1 || (rotates && Boolean(p.label || p.key) && (ctrl.groups.length > 1 || Boolean(badge.tag)))),
          );
          return (
            <div key={p?.key ?? '-'} className="mq-pp">
              {p && showPoolHead ? (
                <span className="mq-ppn">
                  {badge.dotMode ? (
                    <i
                      className={`mq-pdot${badge.dotMode === 'locked' ? ' locked' : ''}`}
                      aria-label={badge.dotMode === 'locked' ? '锁定只用' : '在用'}
                    />
                  ) : null}
                  {groupLabelOf(p.key, p.label)}
                  {badge.tag ? <span className={`mq-pool-tag${badge.dotMode === 'locked' ? ' locked' : ''}`}>{badge.tag}</span> : null}
                </span>
              ) : null}
              {cols.map((k: QuotaCol) => (
                <Meter
                  key={k}
                  kind={k}
                  c={p ? cellOf(s, p, k, now, a) : { kind: 'none', pct: null, at: '', stale: false, tight: false, off: false, title: '' }}
                />
              ))}
            </div>
          );
        })
      )}
    </div>
  );
};

const PhoneSource: React.FC<{
  s: QuotaSource;
  cols: QuotaCol[];
  now: number;
  ops: readonly string[] | undefined;
  actCtx: RowActionsCtx;
  onBackAuto: (source: QuotaSource) => void;
}> = ({ s, cols, now, ops, actCtx, onBackAuto }) => {
  const [picked, setPicked] = useState<boolean | undefined>(undefined);
  const rotates: boolean = rotatesOf(s);
  const open: boolean = rotates || isOpen(s, picked);
  const ctrl: QuotaSourceControls = selectQuotaSourceControls(ops, s);
  const note: string = groupNote(s, open);
  const alert: string = sourceAlert(s, now);
  const notice: string = sourceNotice(s, now);
  const warn: boolean = sourceWarn(s, now);
  const sums: boolean = !rotates && sumsOf(s) && (!open || s.kind === 'gateway') && s.accounts.length > 0;
  const hints = sourceInlineHints(s, cols, now, sums);
  return (
    <section className="mq-pc" data-testid="quota-source" data-source-id={s.id}>
      <div className="mq-ph">
        {rotates ? (
          <b className="mq-pt">{s.title}</b>
        ) : (
          <button type="button" className="mq-pt mq-fold" aria-expanded={open} onClick={() => setPicked(!open)}>
            <ChevronRight className={`mq-chev${open ? ' open' : ''}`} aria-hidden="true" />{s.title}
          </button>
        )}
        {warn && !rotates ? <i className="reddot" aria-label="有号冷却或额度偏低" /> : null}
        {s.link ? <a className="mq-plink" href={s.link} target="_blank" rel="noopener noreferrer">运维台<ExternalLink size={12} aria-hidden="true" /></a> : null}
      </div>
      {note || hints.note ? <p className="mq-pnote" title={usableTitle(s) || undefined}>{[note, alert ? '' : hints.note].filter(Boolean).join(' · ')}</p> : null}
      {alert ? (
        <p className="mq-pwhy" role="status">
          {alert.split(' · ').map((part: string, i: number) => <span key={i}>{part}</span>)}
        </p>
      ) : null}
      {notice ? <p className="mq-pnote mq-pwarn" data-testid="quota-notice">{notice}</p> : null}
      {ctrl.modeBar ? (
        <ModeBar desktop={false} source={s} bar={ctrl.modeBar} busy={actCtx.anyBusy} onBackAuto={onBackAuto} />
      ) : null}
      {sums ? <div className="mq-pp mq-pavg">{cols.map((k: QuotaCol) => <Meter key={k} kind={k} c={avgCell(s, k, now)} />)}</div> : null}
      {open ? s.accounts.map((a: QuotaAccount, i: number) => (
        <PhoneAccount key={`${a.name}:${i}`} s={s} a={a} cols={cols} now={now} ctrl={ctrl} actCtx={actCtx} />
      )) : null}
      {ctrl.singleRotates ? <SingleAccountNote /> : null}
    </section>
  );
};

const SourceBlock: React.FC<{
  s: QuotaSource;
  cols: QuotaCol[];
  now: number;
  ops: readonly string[] | undefined;
  hasActCol: boolean;
  actCtx: RowActionsCtx;
  onBackAuto: (source: QuotaSource) => void;
}> = ({ s, cols, now, ops, hasActCol, actCtx, onBackAuto }) => {
  const [picked, setPicked] = useState<boolean | undefined>(undefined);
  const rotates: boolean = rotatesOf(s);
  const open: boolean = rotates || isOpen(s, picked);
  const foldable: boolean = !rotates;
  const ctrl: QuotaSourceControls = selectQuotaSourceControls(ops, s);
  const note: string = groupNote(s, open);
  const alert: string = sourceAlert(s, now);
  const notice: string = sourceNotice(s, now);
  const warn: boolean = sourceWarn(s, now);
  const sums: boolean = foldable && sumsOf(s) && (!open || s.kind === 'gateway') && s.accounts.length > 0;
  const hints = sourceInlineHints(s, cols, now, sums);
  const toggle = (): void => setPicked(!open);
  return (
    <>
      <div
        className={`mq-row mq-grp${foldable ? ' mq-fold' : ''}`}
        data-testid="quota-source-head"
        data-source-id={s.id}
        {...(foldable
          ? {
              role: 'button',
              tabIndex: 0,
              'aria-expanded': open,
              onClick: toggle,
              onKeyDown: (e: React.KeyboardEvent) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  toggle();
                }
              },
            }
          : {})}
      >
        <div className="mq-name">
          {foldable ? <ChevronRight className={`mq-chev${open ? ' open' : ''}`} aria-hidden="true" /> : null}
          <b>{s.title}</b>
          {foldable && warn ? <i className="reddot mq-gdot" aria-label="有号冷却或额度偏低" title={hints.warnTitle || '有账号冷却或额度低于 20%'} /> : null}
          {note ? <small title={usableTitle(s) || undefined}>{note}</small> : null}
          {s.link ? (
            <a className="mq-link qlink" href={s.link} target="_blank" rel="noopener noreferrer" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
              运维台 <ExternalLink size={12} aria-hidden="true" />
            </a>
          ) : null}
          {!alert && hints.note ? <small className="mq-hint" title={hints.noteTitle || undefined}>{hints.note}</small> : null}
          {alert ? (
            <small className="mq-why" role="status">
              {alert.split(' · ').map((part: string, i: number) => <span key={i}>{part}</span>)}
            </small>
          ) : null}
          {notice ? <small className="mq-warn" data-testid="quota-notice">{notice}</small> : null}
        </div>
        {cols.map((k: QuotaCol) => (sums ? <CellView key={k} c={avgCell(s, k, now)} lab={LAB[k]} /> : <span key={k} />))}
        {hasActCol ? <div className="mq-act-col" aria-hidden="true" /> : null}
      </div>
      {ctrl.modeBar ? (
        <ModeBar desktop source={s} bar={ctrl.modeBar} busy={actCtx.anyBusy} onBackAuto={onBackAuto} />
      ) : null}
      {open
        ? s.accounts.map((a: QuotaAccount, i: number) => (
            <AccountRow
              key={`${a.name}:${i}`}
              s={s}
              a={a}
              cols={cols}
              now={now}
              sub={foldable}
              hasActCol={hasActCol}
              ctrl={ctrl}
              actCtx={actCtx}
            />
          ))
        : null}
      {ctrl.singleRotates ? <SingleAccountNote /> : null}
    </>
  );
};

const DesktopTable: React.FC<{
  t: QuotaTable;
  now: number;
  ops: readonly string[] | undefined;
  actCtx: RowActionsCtx;
  onBackAuto: (source: QuotaSource) => void;
}> = ({ t, now, ops, actCtx, onBackAuto }) => {
  const hasActCol: boolean = t.sources.some((s: QuotaSource) => selectQuotaSourceControls(ops, s).controllable);
  return (
    <div className={`mq mq-n${t.cols.length}${hasActCol ? ' mq-has-act' : ''}`}>
      <div className="mq-row mq-head">
        <span>账号</span>
        {t.cols.map((k: QuotaCol) => <span key={k} title={HEAD_TITLE}>{COL_HEAD[k]}</span>)}
        {hasActCol ? <span aria-hidden="true" /> : null}
      </div>
      {t.sources.map((s: QuotaSource) => (
        <SourceBlock
          key={s.id}
          s={s}
          cols={t.cols}
          now={now}
          ops={ops}
          hasActCol={hasActCol}
          actCtx={actCtx}
          onBackAuto={onBackAuto}
        />
      ))}
    </div>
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
    return (
      <p className="st-faint">
        {q.isLoading ? '读取中…' : q.isError ? '加载额度失败，30 秒后自动重试' : '额度数据还没同步过来'}
      </p>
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
  const hasAnyControl: boolean = d.sources.some((s: QuotaSource) => selectQuotaSourceControls(ops, s).controllable);

  const liveSwitchMeta: QuotaAccountRowMeta | null = liveSwitchSource && liveSwitchAccount
    ? selectQuotaAccountMeta(liveSwitchSource, liveSwitchAccount, now, localProbed[`${liveSwitchSource.id}:${liveSwitchAccount.name}`] ?? 0)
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
    <>
      <div className="mq-top mq-bar">
        <span className="mq-desc">
          {hasAnyControl
            ? '各账号当前窗口剩余额度；配了 2 个及以上 Antigravity 号时可直接手动切号'
            : '各账号当前窗口剩余额度，点来源展开明细'}
        </span>
        <span className="mq-legend" aria-hidden="true">
          <span className="mq-leg"><i className="mq-dot-blue" />{hasAnyControl ? '在用 / 手动' : '在用'}</span>
          {hasAnyControl ? <span className="mq-leg"><i className="mq-dot-amber" />锁定 / 冷却</span> : null}
          <span className="mq-leg"><i className="mq-dot-red" />{hasAnyControl ? '低于 20% 或需重登' : '低于 20% 或冷却'}</span>
        </span>
        <span className="upd">
          {read ? <span title="最近一次读数">{read}</span> : null}
          {read ? <span className="qsep" aria-hidden="true">·</span> : null}
          <button
            type="button"
            className="st-link"
            disabled={busy}
            title="立即重新拉取各来源额度（5 分钟内最多查询一次）"
            onClick={() => {
              if (anyBusy) return;
              setReceipt(null);
              void refresh.run({ op_id: newOpId(), kind: 'quota_refresh', payload: {} });
            }}
          >
            {refreshBusy ? '读取中…' : '刷新'}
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

      {relogin ? <div className="mq-alert" role="alert"><i />{relogin}</div> : null}
      {!d.sources.length ? <p className="st-faint">还没配额度来源，配好后会自动同步。</p> : null}

      {desktop
        ? null
        : tablesOf(d.sources).flatMap((t: QuotaTable) =>
            t.sources.map((s: QuotaSource) => (
              <PhoneSource
                key={s.id}
                s={s}
                cols={t.cols}
                now={now}
                ops={ops}
                actCtx={actCtx}
                onBackAuto={handleBackAuto}
              />
            )),
          )}

      {desktop ? (
        <>
          {tablesOf(d.sources).map((t: QuotaTable) => (
            <DesktopTable
              key={t.cols.join()}
              t={t}
              now={now}
              ops={ops}
              actCtx={actCtx}
              onBackAuto={handleBackAuto}
            />
          ))}
        </>
      ) : null}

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
    </>
  );
};
