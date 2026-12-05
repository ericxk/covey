import React, { useState } from 'react';
import { ChevronRight, ExternalLink } from 'lucide-react';
import type { QuotaAccount, QuotaData, QuotaPool, QuotaSource } from '@shared/api.interface';
import { newOpId, useQuota } from '@client/src/hooks/use-workbench';
import { useOutboxOp, type OutboxOp } from './sendOp';
import { useTick } from './ui';
import {
  COL_HEAD,
  accountActive,
  accountWarn,
  avgCell,
  cellOf,
  groupNote,
  isOpen,
  nameOf,
  readWords,
  reloginLine,
  rotatesOf,
  rowNote,
  sourceAlert,
  sourceInlineHints,
  sourceWarn,
  sumsOf,
  tablesOf,
  usableTitle,
  type Cell,
  type QuotaCol,
  type QuotaTable,
} from './quota';
import './quota.css';

/* 设置页「账号与额度」页签（数据约定 v42，样张 F）：账号｜5 小时剩余｜周剩余一张表，格里只有百分比、细条、时刻；只有日窗口的来源
 * （比如每个模型一份每日额度）另起一张表，账号｜日剩余（tablesOf）。agy 展开（一个号一行，只画这个号近 7 天跑过的模型池）；网关和外接来源
 * 折成一行平均值，点开看每个号；各管各的来源（pooled 为 false）展开、不写平均。只有一个操作：右上角「刷新」。 */

/** 表头的悬停：一格的数和来源那一行的平均怎么来的 */
const HEAD_TITLE: string =
  '各账号当前窗口剩余额度；同名多窗口取最小值。\n' +
  '不可用账号灰色显示，分组均值按 0 计入。';

const Bar: React.FC<{ c: Cell }> = ({ c }) => {
  if (c.kind === 'none') return null;
  const cls: string = c.kind === 'out' ? ' out' : c.tight ? ' tight' : '';
  return (
    <span className={`qb${cls}${c.off ? ' off' : ''}${c.stale ? ' stale' : ''}`} role="img" aria-label={c.kind === 'out' ? '用完' : c.off ? `剩 ${c.pct}%（受限）` : `剩 ${c.pct}%`}>
      <i style={{ width: `${c.pct ?? 0}%` }} />
    </span>
  );
};

const CellView: React.FC<{ c: Cell; lab: string; pool?: string; dot?: boolean }> = ({ c, lab, pool, dot }) => (
  <div className={`mq-c${c.kind === 'out' ? ' out' : c.tight ? ' tight' : ''}${c.stale ? ' stale' : ''}${c.off ? ' off' : ''}${c.kind === 'none' ? ' none' : ''}`} title={c.title || undefined}>
    {pool ? <span className="pool">{dot ? <i className="mq-pdot" aria-label="在用" title="当前正在使用此模型池" /> : null}{pool}</span> : null}
    <span className="lab">{lab}</span>
    <span className="n">{c.kind === 'none' ? '—' : c.kind === 'out' ? '用完' : `${c.pct}%`}</span>
    <span className="b"><Bar c={c} /></span>
    <span className="t">{c.off ? <em className="mq-off short">受限</em> : null}{c.at}</span>
  </div>
);

/** 一个号在一列里的格子：一个池一格，两个池同一格上下两行（池名在上，蓝点标在在用的那个池名前） */
const LAB: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '周', day: '日' };

const Cells: React.FC<{ s: QuotaSource; a: QuotaAccount; kind: QuotaCol; now: number }> = ({ s, a, kind, now }) => {
  const lab: string = LAB[kind];
  if (!a.pools.length) return <div className="mq-c none"><span className="lab">{lab}</span><span className="n">—</span></div>;
  if (a.pools.length === 1) return <CellView c={cellOf(s, a.pools[0], kind, now, a)} lab={lab} />;
  return (
    <div className="mq-two">
      {a.pools.map((p: QuotaPool) => <CellView key={p.key} c={cellOf(s, p, kind, now, a)} lab={lab} pool={p.label} dot={p.active} />)}
    </div>
  );
};

const AccountRow: React.FC<{ s: QuotaSource; a: QuotaAccount; cols: QuotaCol[]; now: number; sub?: boolean }> = ({ s, a, cols, now, sub }) => {
  const note: string = rowNote(a);
  // Harness 的账号池（rotatesOf）里用完的号 Harness 自己换掉，不算有事；要重新登录的照标
  const red: boolean = a.state === 'login_required' || (!rotatesOf(s) && accountWarn(s, a, now));
  const active: boolean = accountActive(a);
  const mark: string = red ? 'reddot' : active ? 'dot' : 'nodot';
  const showAlias: boolean = Boolean(a.login && a.name && a.name !== a.login);
  return (
    <div className={`mq-row${sub ? ' mq-sub' : ''}${note ? ' login' : ''}`}>
      <div className="mq-name">
        <i
          className={mark}
          aria-label={red ? '额度偏低或冷却' : active ? '当前在用' : undefined}
          title={red ? '该账号存在低于 20%、冷却或需重新登录项' : active ? '当前正在使用此账号' : undefined}
        />
        {showAlias ? (
          <span className="mq-acct" title={`${a.name}（${a.login}）`}>
            <span className="mq-alias">{a.name}</span>
            <small className="mq-login">{a.login}</small>
          </span>
        ) : (
          <span>{nameOf(a)}</span>
        )}
      </div>
      {note ? <span className="msg">{note}</span> : cols.map((k: QuotaCol) => <Cells key={k} s={s} a={a} kind={k} now={now} />)}
    </div>
  );
};

const SourceBlock: React.FC<{ s: QuotaSource; cols: QuotaCol[]; now: number }> = ({ s, cols, now }) => {
  const [picked, setPicked] = useState<boolean | undefined>(undefined);
  // Harness 的账号池一直展开、不能折起（每个号在用哪一池要看得见）
  const rotates: boolean = rotatesOf(s);
  const open: boolean = rotates || isOpen(s, picked);
  const foldable: boolean = !rotates;
  const note: string = groupNote(s, open);
  const alert: string = sourceAlert(s, now);
  const warn: boolean = sourceWarn(s, now);
  const sums: boolean = foldable && sumsOf(s) && (!open || s.kind === 'gateway') && s.accounts.length > 0;
  const hints = sourceInlineHints(s, cols, now, sums);
  const toggle = (): void => setPicked(!open);
  return (
    <>
      <div
        className={`mq-row mq-grp${foldable ? ' mq-fold' : ''}`}
        {...(foldable ? { role: 'button', tabIndex: 0, 'aria-expanded': open, onClick: toggle, onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } } } : {})}
      >
        <div className="mq-name">
          {foldable ? <ChevronRight className={`mq-chev${open ? ' open' : ''}`} aria-hidden="true" /> : null}
          <b>{s.title}</b>
          {foldable && warn ? <i className="reddot mq-gdot" aria-label="有号冷却或额度偏低" title={hints.warnTitle || '有账号冷却或额度低于 20%'} /> : null}
          {note ? <small title={usableTitle(s) || undefined}>{note}</small> : null}
          {s.link ? (
            <a className="mq-link qlink" href={s.link} target="_blank" rel="noopener noreferrer" onClick={(e: React.MouseEvent) => e.stopPropagation()}>运维台 <ExternalLink size={12} aria-hidden="true" /></a>
          ) : null}
          {!alert && hints.note ? <small className="mq-hint" title={hints.noteTitle || undefined}>{hints.note}</small> : null}
          {alert ? <small className="mq-why" role="status">{alert}</small> : null}
        </div>
        {cols.map((k: QuotaCol) => (sums ? <CellView key={k} c={avgCell(s, k, now)} lab={LAB[k]} /> : <span key={k} />))}
      </div>
      {open ? s.accounts.map((a: QuotaAccount, i: number) => <AccountRow key={`${a.name}:${i}`} s={s} a={a} cols={cols} now={now} sub={foldable} />) : null}
    </>
  );
};

export const QuotaPanel: React.FC = () => {
  const q = useQuota();
  const now: number = useTick(30000);
  const refresh: OutboxOp = useOutboxOp('quota:refresh');
  const d: QuotaData | undefined = q.data?.data;
  if (!d) return <p className="st-faint">{q.isLoading ? '读取中…' : q.isError ? '加载额度失败，30 秒后自动重试' : '尚未同步额度数据'}</p>;
  const said: string = refresh.line;
  const bad: boolean = refresh.phase === 'failed' || refresh.phase === 'unsent';
  const busy: boolean = refresh.busy || d.refresh.busy;
  const relogin: string = reloginLine(d);
  const read: string = readWords(d);
  return (
    <>
      <div className="mq-top mq-bar">
        <span className="mq-desc">各账号当前窗口剩余额度；点击来源可展开明细</span>
        <span className="mq-legend" aria-hidden="true">
          <span className="mq-leg"><i className="mq-dot-blue" />在用</span>
          <span className="mq-leg"><i className="mq-dot-red" />低于 20% 或冷却</span>
        </span>
        <span className="upd">
          {read ? <span title="最近一次读数">{read}</span> : null}
          {read ? <span className="qsep" aria-hidden="true">·</span> : null}
          <button
            type="button"
            className="st-link"
            disabled={busy}
            title="立即重新拉取各来源额度（5 分钟内最多查询一次）"
            onClick={() => void refresh.run({ op_id: newOpId(), kind: 'quota_refresh', payload: {} })}
          >
            {busy ? '读取中…' : '刷新'}
          </button>
        </span>
      </div>
      {said ? <div className={`st-rc${bad ? ' bad' : ''}`} role={bad ? 'alert' : 'status'}>{said}</div> : null}
      {relogin ? <div className="mq-alert" role="alert"><i />{relogin}</div> : null}
      {!d.sources.length ? <p className="st-faint">当前未配置额度来源，配置后将自动同步。</p> : null}
      {tablesOf(d.sources).map((t: QuotaTable) => (
        <div className={`mq mq-n${t.cols.length}`} key={t.cols.join()}>
          <div className="mq-row mq-head">
            <span>账号</span>
            {t.cols.map((k: QuotaCol) => <span key={k} title={HEAD_TITLE}>{COL_HEAD[k]}</span>)}
          </div>
          {t.sources.map((s: QuotaSource) => <SourceBlock key={s.id} s={s} cols={t.cols} now={now} />)}
        </div>
      ))}
    </>
  );
};
