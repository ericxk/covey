import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, NavLink, useParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Clock, ExternalLink, Search, X } from 'lucide-react';
import { SELFHOST } from '@client/src/selfhost/flag';
import type {
  SettingsConfigAssist,
  SettingsConfigPage,
  SettingsData,
  SettingsError,
  SettingsGroupItem,
  SettingsGroupsPage,
  SettingsMainPage,
  SettingsProxyContact,
  SettingsProxyPage,
  SettingsRow,
  SettingsTone,
  SettingsTopicPage,
  SettingsWorkspaceItem,
  SettingsWorkspacePage,
} from '@shared/api.interface';
import { newOpId, useMemoryMode, useQuota, useSettings, useUpgrade } from '@client/src/hooks/use-workbench';
import { MainMemory } from './MainMemory';
import { UpgradePanel } from './Upgrade';
import { QuotaPanel } from './Quota';
import { QUOTA_TAB, capsuleOf, quotaOn } from './quota';
import { UPGRADE_TAB, upgradeMark, upgradeOn } from './upgrade';
import { canDo } from './v34';
import { Head } from './Shell';
import { ago } from './topicText';
import { useTick } from './ui';
import { pickKind } from './launch';
import { opWords, plainReceipt } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import * as RP from './reposPage';
import { movedTo, settingsTabsLeft } from './pathsDevices';
import { recentLines, type RecentLine } from './assistRecent';
import { countByTab, filterGroups, sameWhen, searchGroups, whenLine, type SearchGroup, type SearchItem } from './settingsSearch';
import './settings.css';

/* ---------- 发件：每个动作一个 id，保存中 → 回执（Covey 回的话，回执前 Covey 已推新快照）→ 立刻重拉快照，2 秒后再拉一次保险 ---------- */
/** late：等满了 Covey 还没回音（不是失败：操作还在发件箱里，Covey 回来会照做；说法同 opWords，P1-C2） */
export interface Phase {
  phase: 'saving' | 'done' | 'failed' | 'late';
  message: string;
}
export interface Ops {
  st: Record<string, Phase>;
  run: (id: string, payload: Record<string, unknown>) => Promise<void>;
}

export function useOps(): Ops {
  const qc = useQueryClient();
  const [st, setSt] = useState<Record<string, Phase>>({});
  const alive = useRef<boolean>(true);
  // 同一格连点几次：只认最后一次的进度和回执，前一次晚到的回执不再改这一格（T970：点了不锁，可以接着改）
  const seq = useRef<Record<string, number>>({});
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const run = useCallback(
    async (id: string, payload: Record<string, unknown>): Promise<void> => {
      const mine: number = (seq.current[id] = (seq.current[id] ?? 0) + 1);
      const put = (p: Phase): void => {
        if (alive.current && seq.current[id] === mine) setSt((s: Record<string, Phase>) => ({ ...s, [id]: p }));
      };
      // 失败的提示 8 秒后收起（还是这一条才收）
      const fade = (message: string): void => {
        window.setTimeout(() => {
          if (alive.current) setSt((s: Record<string, Phase>) => (s[id]?.phase === 'failed' && s[id].message === message ? { ...s, [id]: { phase: 'done', message: '' } } : s));
        }, 8000);
      };
      put({ phase: 'saving', message: '' });
      // Covey 回执前已经推了新快照：跟踪器问到回执就重取设置（opTrack.pullPlan），取回来了才算保存完（格子在这之前显示“保存中”）
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload }, qc);
      if (r.phase === 'unsent') {
        const message = opWords('unsent', r.message);
        put({ phase: 'failed', message });
        fade(message);
        return;
      }
      if (r.phase === 'timeout') {
        put({ phase: 'late', message: opWords('timeout') });
        return;
      }
      await r.settled;
      const message = r.phase === 'done' ? plainReceipt(r.message) : opWords('failed', r.message);
      put({ phase: r.phase, message });
      if (r.phase === 'failed') fade(message);
    },
    [qc],
  );
  return { st, run };
}

export const Receipt: React.FC<{ s?: Phase; cell?: boolean }> = ({ s, cell }) => {
  if (!s) return null;
  if (cell) {
    // 配置页的格子：保存中、成功都不占位（格子自己有转圈和半透明）；失败是格子下方浮着的一条，不撑高格子
    return s.phase === 'failed' ? <div className="st-pop" role="alert">{s.message}</div> : s.phase === 'late' ? <div className="st-pop late" role="status">{s.message}</div> : null;
  }
  if (s.phase === 'saving') return <div className="st-rc">保存中…</div>;
  if (s.phase === 'failed') return <div className="st-rc bad">{s.message}</div>;
  return s.message ? <div className="st-rc">{s.message}</div> : null;
};

/* ---------- 零件 ---------- */
const TONE: Record<SettingsTone, string> = { green: 'result', orange: 'waiting', red: 'stopped', neutral: 'queued', blue: 'running' };
const Tag: React.FC<{ tone: SettingsTone; text: string }> = ({ tone, text }) => <span className={`pill tone-${TONE[tone] ?? 'queued'}`}>{text}</span>;

/** 去飞书：只用在网页上做不了、非得去飞书卡上处理的地方（代答的网页登录要扫码）；有链接就在新窗口打开机器人，没有就写去哪里。
 * 各页顶上的「去飞书改」已下线（T970）：网页上能改的都在页面上，改不了的那一行说明里写着去哪 */
const FeishuLink: React.FC<{ feishu: string; text: string }> = ({ feishu, text }) =>
  feishu ? (
    <a className="st-link" href={feishu} target="_blank" rel="noopener noreferrer">{text}<ExternalLink /></a>
  ) : <span className="st-faint">在飞书机器人菜单里处理</span>;

/** 页头：一句概况，右边是这一页自己的主按钮（开启代答、刷新）；两样都没有就不占位 */
const Top: React.FC<{ summary: string; extra?: React.ReactNode }> = ({ summary, extra }) =>
  summary || extra ? (
    <div className="st-top">
      <div className="st-sum">{summary}</div>
      {extra}
    </div>
  ) : null;

/** 两步确认：先点“移除”，行内换成“确认移除 / 取消”；文案写清楚丢什么 */
export const Confirm: React.FC<{ text: string; ok: string; busy?: boolean; onOk: () => void; onNo: () => void }> = ({ text, ok, busy, onOk, onNo }) => (
  <div className="st-edit st-ask">
    <span className="st-usev">{text}</span>
    <button type="button" className={`btn sm${ok === "确定改" ? " pri" : " danger"}`} disabled={busy} onClick={onOk}>{ok}</button>
    <button type="button" className="btn sm st-quiet" onClick={onNo}>取消</button>
  </div>
);

const Choice: React.FC<{ row: SettingsRow; busy: boolean; onPick: (v: string) => void; compact?: boolean }> = ({ row, busy, onPick, compact }) => {
  // 配置页的格子（compact）：一个选项是只读文字，其余一律下拉；别处照旧：多于 5 个下拉
  const kind: 'one' | 'sel' | 'seg' = compact ? pickKind(row.options) : row.options.length > 5 ? 'sel' : 'seg';
  if (kind === 'one') {
    return <span className="st-one" title={row.text}>{row.options[0]?.text ?? row.text}</span>;
  }
  if (kind === 'sel') {
    return (
      <select className="st-sel" title={row.text} value={row.current} disabled={busy} aria-label={row.label} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onPick(e.target.value)}>
        {row.options.some((o) => o.value === row.current) ? null : <option value={row.current}>{row.text}</option>}
        {row.options.map((o) => <option key={o.value} value={o.value} title={o.text}>{o.text}</option>)}
      </select>
    );
  }
  return (
    <div className="st-opts" role="radiogroup" aria-label={row.label}>
      {row.options.map((o) => (
        <button key={o.value} title={o.text} type="button" role="radio" aria-checked={o.value === row.current} className={`st-opt${o.value === row.current ? ' on' : ''}`} disabled={busy} onClick={() => o.value !== row.current && onPick(o.value)}>
          {o.text}
        </button>
      ))}
    </div>
  );
};

/** 字长的项：手机上占整行 */
const WIDE: Set<string> = new Set(['t_model', 'model', 'r_model', 'l_model', 'a_model', 't_space', 'space', 'subagent', 'assist']);

const RowView: React.FC<{ row: SettingsRow; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; cell?: boolean; stale?: boolean }> = ({ row, ops, mk, cell, stale }) => {
  const s: Phase | undefined = ops.st[row.key];
  const busy: boolean = s?.phase === 'saving';
  // 乐观更新（T970）：点了马上照选的画，不转圈、不变灰、不锁（格子里的下拉）；这一格最后一次改动有了结果（新快照已取回）再以快照为准，
  // 没成功就回到快照的值并浮一条原因。联动的后几格要等 Covey 算，显示“更新中…”（linked）
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
  }, [row.current, s?.phase]);
  const shown: SettingsRow =
    want !== null
      ? { ...row, current: want, text: row.options.find((o) => o.value === want)?.text ?? row.text }
      : row;
  return (
    <div className={cell ? `st-cell${WIDE.has(row.key) ? ' wd' : ''}${row.key === 'subagent' ? ' x2' : ''}${busy ? ' saving' : ''}${stale ? ' upd' : ''}` : 'st-r'}>
      <div className="st-l" title={row.when ? `生效：${row.when}` : undefined}>{row.label}</div>
      <div className="st-c">
        {stale ? (
          <span className="st-one st-wait" aria-live="polite">更新中…</span>
        ) : row.editable ? (
          <Choice
            compact={cell}
            row={shown}
            busy={busy && !cell}
            onPick={(v: string) => {
              setWant(v);
              void ops.run(row.key, mk ? mk(row, v) : { what: 'row', kind: row.kind, option: v });
            }}
          />
        ) : (
          <div className="st-ro"><span className="st-val" title={`${row.text}（网页上只读，在飞书设置卡上改）`}>{row.text}</span></div>
        )}
        <Receipt s={s} cell={cell} />
      </div>
    </div>
  );
};

const Rows: React.FC<{ rows: SettingsRow[]; ops: Ops; head?: React.ReactNode; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ rows, ops, head, mk }) => (
  <div className="st-list">
    {head}
    {rows.map((r: SettingsRow) => <RowView key={r.key} row={r} ops={ops} mk={mk} />)}
  </div>
);

/** 联动：Harness → 供应商 → 模型 → 思考预算。同一组里前面的项正在保存，后面的项在新快照到来前显示“更新中…”；辅助模型的 Harness 行 key 是 assist */
const LINK = /^(?:t_|r_|l_|a_|p_)?(harness|provider|model|effort)$/;
const LINK_ORDER: string[] = ['harness', 'provider', 'model', 'effort'];
const role = (key: string): string => (key === 'assist' ? 'harness' : LINK.exec(key)?.[1] ?? '');
const linked = (g: SettingsRow[], i: number, ops: Ops): boolean => {
  const me: number = LINK_ORDER.indexOf(role(g[i].key));
  if (me < 1) return false;
  return g.some((r: SettingsRow) => {
    const at: number = LINK_ORDER.indexOf(role(r.key));
    return at >= 0 && at < me && ops.st[r.key]?.phase === 'saving';
  });
};

/** 配置页的紧凑排版：按 key 分行（每行一组格子），数据里没有的 key 跳过；不认识的 key 放到最后一行。start（直接开工）在下线，有就照旧一行显示 */
const Grid: React.FC<{ rows: SettingsRow[]; layout: string[][]; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; bare?: boolean }> = ({ rows, layout, ops, mk, bare }) => {
  const by: Record<string, SettingsRow> = {};
  rows.forEach((r: SettingsRow) => { by[r.key] = r; });
  const known: Set<string> = new Set(layout.flat());
  const groups: SettingsRow[][] = layout.map((g: string[]) => g.filter((k: string) => by[k]).map((k: string) => by[k])).filter((g: SettingsRow[]) => g.length);
  const rest: SettingsRow[] = rows.filter((r: SettingsRow) => !known.has(r.key));
  if (rest.length) groups.push(rest);
  if (!groups.length) return null;
  const body = groups.map((g: SettingsRow[]) => (
    <div key={g[0].key} className={`st-gr cfg n${Math.min(g.length, 4)}`}>
      {g.map((r: SettingsRow, i: number) => <RowView key={r.key} row={r} ops={ops} mk={mk} cell stale={linked(g, i, ops)} />)}
    </div>
  ));
  return bare ? <>{body}</> : <div className="st-list">{body}</div>;
};
const TOPIC_LAYOUT: string[][] = [['t_harness', 't_provider', 't_model', 't_effort'], ['t_space', 't_run_mode']];
/** 管家和负责人（T982 起同一套配置）：一组格子，压缩阈值接在思考预算后面（4 列放不下就换到下一行，不另起一组） */
const MAIN_LAYOUT: string[][] = [['harness', 'provider', 'model', 'effort', 'compact', 'space'], ['mode']];
/** v36 专项负责人自己的一段：T982 起新版不推，只给旧版 Covey 推来的用 */
const LEAD_LAYOUT: string[][] = [['l_harness', 'l_provider', 'l_model', 'l_effort']];
/** 代答话题的模型（T970）：和配置页同一套格子，Harness → 供应商 → 模型 → 思考预算联动 */
const PROXY_LAYOUT: string[][] = [['p_harness', 'p_provider', 'p_model', 'p_effort']];
/** 辅助模型（T884）：分流、整理专项、记忆自己长这些后台活都用这一个；T924 起和上面几段一样，选了 Harness 再选供应商、模型、思考预算；管家关着也能改 */
const ASSIST_LAYOUT: string[][] = [['assist', 'a_provider', 'a_model', 'a_effort']];

export const Note: React.FC<{ text?: string }> = ({ text }) => (text ? <p className="st-note">{text}</p> : null);

/** 生效时机（T970）：一组设置下面一行灰字，前面一个小钟；Covey 推了 when 才有（settingsSearch.whenLine 拼这一句） */
const Eff: React.FC<{ text: string }> = ({ text }) => (text ? <p className="st-eff"><Clock aria-hidden="true" />{text}</p> : null);

const ErrorPage: React.FC<{ error: string }> = ({ error }) => (
  <div className="st-empty">
    <p>{error}</p>
  </div>
);
const isErr = (p: unknown): p is SettingsError => !!p && typeof p === 'object' && typeof (p as SettingsError).error === 'string';

/* ---------- 各页 ---------- */
const TopicTab: React.FC<{ p: SettingsTopicPage; ops: Ops }> = ({ p, ops }) => (
  <>
    <Top summary={p.summary} />
    <Rows rows={p.rows} ops={ops} />
    <Note text={p.note} />
    <Note text={p.start_note} />
    {p.trusted ? (
      <>
        <h3 className="st-h">记住的工作区</h3>
        <div className="st-list">
          {p.trusted.length ? p.trusted.map((t) => (
            <div key={t.key} className="st-r st-tr">
              <div className="st-c">
                <div className="st-ro"><span className="st-val">{t.text}</span>
                  <button type="button" className="st-link" disabled={ops.st[`untrust:${t.key}`]?.phase === 'saving'} onClick={() => void ops.run(`untrust:${t.key}`, { what: 'untrust', key: t.key })}>移除</button>
                </div>
                <Receipt s={ops.st[`untrust:${t.key}`]} />
              </div>
            </div>
          )) : <div className="st-r st-tr"><span className="st-faint">还没有记住的工作区</span></div>}
        </div>
      </>
    ) : null}
    {p.more.length ? (
      <>
        <h3 className="st-h">更多</h3>
        <Rows rows={p.more} ops={ops} />
        <Note text={p.more_note} />
      </>
    ) : null}
    <Note text={p.locked} />
  </>
);

/** 记住的工作区：管家问过“以后这类直接开工吗”、主人同意过的，每项可移除 */
const Trusted: React.FC<{ items: { key: string; text: string }[]; ops: Ops }> = ({ items, ops }) => (
  <>
    <h4 className="st-h4">记住的工作区</h4>
    <div className="st-list">
      {items.length ? items.map((t) => (
        <div key={t.key} className="st-r st-tr">
          <div className="st-c">
            <div className="st-ro"><span className="st-val">{t.text}</span>
              <button type="button" className="st-link" disabled={ops.st[`untrust:${t.key}`]?.phase === 'saving'} onClick={() => void ops.run(`untrust:${t.key}`, { what: 'untrust', key: t.key })}>移除</button>
            </div>
            <Receipt s={ops.st[`untrust:${t.key}`]} />
          </div>
        </div>
      )) : <div className="st-r st-tr"><span className="st-faint">还没有记住的工作区</span></div>}
    </div>
  </>
);

/** 后台活最近一次：每个功能一行，功能、用了谁、结果、原因、耗时、时间（只有原因码的说法，没有原话） */
const RecentTable: React.FC<{ lines: RecentLine[] }> = ({ lines }) => (
  <>
    <h4 className="st-h4">后台活最近一次</h4>
    {lines.length ? (
      <div className="st-list st-rec" role="table" aria-label="后台活最近一次">
        <div className="st-rec-r st-rec-h" role="row">
          {['功能', '用了谁', '结果', '原因', '耗时', '时间'].map((t: string) => <span key={t} role="columnheader">{t}</span>)}
        </div>
        {lines.map((x: RecentLine) => (
          <div key={x.key} className={`st-rec-r ${x.tone}`} role="row">
            <span className="st-rec-f" role="cell">{x.feature}</span>
            <span className="st-rec-w" role="cell" title={x.who}>{x.who}</span>
            <span className={`st-rec-o ${x.tone}`} role="cell">{x.result}</span>
            <span className="st-rec-y" role="cell" title={x.why}>{x.why || '—'}</span>
            <span className="st-rec-t" role="cell">{x.took}</span>
            <span className="st-rec-a" role="cell">{x.when}</span>
          </div>
        ))}
      </div>
    ) : <p className="st-note">还没有后台活调过模型。</p>}
  </>
);

/* ---------- A 版（T970，主人在三版样张里选的：像 Linear、ChatGPT、Open WebUI）：段名在卡片外，卡片里一行一项，
 * 名字、说明、生效时机在左，控件在右；“谁用哪个模型”一行一颗按钮，点开弹层里是原来的联动格子 ---------- */

/** 说明里讲生效的那几句：下面已有生效时机一行时不再念一遍（按“；”“，”拆开，去掉带“生效”的小句） */
const leadNote = (note: string | undefined, eff: string): string => {
  const text: string = (note ?? '').trim().replace(/。$/u, '');
  if (!text || !eff) return text;
  return text.split('；').map((part: string) => part.split('，').filter((bit: string) => !bit.includes('生效')).join('，'))
    .filter((part: string) => part.length > 0).join('；');
};

/** 长说明只留第一句（“；”之前）：辅助模型的说明后半段讲“自动”怎么挑，选项本身已经写着 */
const firstClause = (text: string): string => text.split('；')[0];

/** 卡片里的一行：名字、说明、生效时机（小钟灰字）在左，控件在右 */
const Item: React.FC<{ label: string; desc?: string; eff?: string; extra?: React.ReactNode; children?: React.ReactNode }> = ({ label, desc, eff, extra, children }) => (
  <div className="st-item">
    <div className="st-item-t">
      <div className="st-item-l">{label}</div>
      {desc ? <div className="st-item-d">{desc}</div> : null}
      {extra}
      {eff ? <div className="st-item-e"><Clock aria-hidden="true" />{eff}</div> : null}
    </div>
    {children ? <div className="st-item-c">{children}</div> : null}
  </div>
);

/** 一行一个下拉：点了马上照选的画（乐观更新），有了结果以快照为准，没成功回到快照的值并浮一条原因 */
const SelectControl: React.FC<{ row: SettingsRow; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ row, ops, mk }) => {
  const s: Phase | undefined = ops.st[row.key];
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
  }, [row.current, s?.phase]);
  const shown: SettingsRow = want !== null ? { ...row, current: want, text: row.options.find((o) => o.value === want)?.text ?? row.text } : row;
  return (
    <div className="st-selc">
      {row.editable ? (
        <Choice compact row={shown} busy={false} onPick={(v: string) => { setWant(v); void ops.run(row.key, mk ? mk(row, v) : { what: 'row', kind: row.kind, option: v }); }} />
      ) : <span className="st-one" title={`${row.text}（网页上只读，在飞书设置卡上改）`}>{row.text}</span>}
      <Receipt s={s} cell />
    </div>
  );
};

/** 一行设置（Claude Code 子 Agent、压缩阈值这类单独一项） */
const LineView: React.FC<{ row: SettingsRow; ops: Ops; desc?: string }> = ({ row, ops, desc }) => (
  <Item label={row.label} desc={desc} eff={row.when}><SelectControl row={row} ops={ops} /></Item>
);

/** 说明开头重复了标签（“子 Agent 对所有……”）就去掉，放在标签下面不念两遍 */
const descOf = (note: string, label: string): string => (note.startsWith(label) ? note.slice(label.length).trim() : note);

/** 模型那几行（Harness、供应商、模型、思考预算）和别的行分开 */
const isModelRow = (r: SettingsRow): boolean => role(r.key) !== '';

/** 选模型：按钮上写 Harness · 模型 · 思考预算，点开弹层里是原来的联动格子（Harness → 供应商 → 模型 → 思考预算），点外面或 Esc 收起 */
const ModelPicker: React.FC<{ title: string; rows: SettingsRow[]; layout: string[][]; ops: Ops; eff?: string; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ title, rows, layout, ops, eff, mk }) => {
  const [open, setOpen] = useState<boolean>(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent): void => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);
  const of = (r: string): SettingsRow | undefined => rows.find((x: SettingsRow) => role(x.key) === r);
  const head: string = of('harness')?.text ?? rows[0]?.text ?? '';
  const rest: string[] = [of('model')?.text ?? '', of('effort')?.text ?? ''].filter((t: string) => t.length > 0);
  const saving: boolean = rows.some((r: SettingsRow) => ops.st[r.key]?.phase === 'saving');
  const bad: Phase | undefined = rows.map((r: SettingsRow) => ops.st[r.key]).find((x: Phase | undefined) => x?.phase === 'failed' || x?.phase === 'late');
  return (
    <div className="st-pickw" ref={box}>
      <button type="button" className={`st-pick${open ? ' on' : ''}`} aria-expanded={open} aria-label={`${title}：${[head, ...rest].join('，')}`} onClick={() => setOpen(!open)}>
        <b>{head}</b>
        {rest.map((t: string, i: number) => <span key={`${i}-${t}`} className="st-pick-r"><i>·</i>{t}</span>)}
        {saving ? <em className="st-pick-s">保存中</em> : null}
      </button>
      {open ? (
        <div className="st-popx" role="dialog" aria-label={title}>
          <div className="st-popx-h">{title}</div>
          <Grid rows={rows} layout={layout} ops={ops} mk={mk} />
          <Eff text={eff ?? ''} />
        </div>
      ) : null}
      {!open && bad ? <Receipt s={bad} cell /> : null}
    </div>
  );
};

/** 后台活最近一次：一行摘要，没成的写出功能、时间和原因（红字），其余写成功；点“看明细”展开小表（RecentTable） */
const RecentSummary: React.FC<{ lines: RecentLine[] }> = ({ lines }) => {
  const [open, setOpen] = useState<boolean>(false);
  if (!lines.length) return <p className="st-recsum">后台活还没调过模型。</p>;
  const bad: RecentLine[] = lines.filter((x: RecentLine) => x.tone === 'bad');
  const ok: string[] = lines.filter((x: RecentLine) => x.tone === 'ok').map((x: RecentLine) => x.feature);
  const off: string[] = lines.filter((x: RecentLine) => x.tone === 'off').map((x: RecentLine) => x.feature);
  return (
    <>
      <p className="st-recsum">
        后台活最近一次：
        {bad.map((x: RecentLine) => <span key={x.key} className="bad">{x.feature} {x.when}没成{x.why ? `（${x.why}）` : ''}；</span>)}
        {ok.length ? `${ok.join('、')}成功` : ''}{off.length ? `${ok.length ? '；' : ''}${off.join('、')}没调模型` : ''}
        <button type="button" className="st-link" onClick={() => setOpen(!open)}>{open ? '收起' : '看明细'}</button>
      </p>
      {open ? <RecentTable lines={lines} /> : null}
    </>
  );
};

/** 管家和负责人：T982 起两者用同一套配置，新版 Covey 只推 main 一段；旧版 Covey 还推 lead 时多一行“专项负责人”；
 * 压缩阈值紧跟在它们后面（讲的是管家的会话） */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops }> = ({ main, lead, ops }) => {
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(isModelRow);
  const mainEff: string = whenLine(mainModel);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item label={main.title} desc={leadNote(main.note, mainEff)} eff={mainEff}>
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} />
        </Item>
      ) : null}
      {lead && lead.rows.length ? (
        <Item label={lead.title} desc={leadNote(lead.note, leadEff)} eff={leadEff}>
          <ModelPicker title={`${lead.title}的模型`} rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} eff={leadEff} />
        </Item>
      ) : null}
      {(main?.rows ?? []).filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => (
        <LineView key={r.key} row={r} ops={ops} desc={r.key === 'compact' ? '管家的会话超过这么长，先压缩再接着做' : undefined} />
      ))}
    </>
  );
};

/** 辅助模型“现在：…”那一行：点名了 Harness、模型也用得上时，按钮上已经写着同样的 Harness · 模型 · 思考预算，不再念一遍；
 * 自动（按钮只写“自动（跟随管家）”）、不用模型、用不了时照写 */
const assistNow = (a: NonNullable<SettingsConfigPage['assist']>): string => {
  const named: boolean = a.rows.some((r: SettingsRow) => role(r.key) === 'model');
  const words: string = a.words ?? '';
  return named && words.startsWith('现在：') ? '' : words;
};

/** 配置（v22）：和飞书设置卡的「配置」同几项；T970 A 版：两段卡片——用哪个模型（新话题、Claude Code 子 Agent、管家和负责人、
 * 压缩阈值）、后台活（辅助模型，下面紧跟后台活最近一次）。子 Agent 只管跑在 Claude Code 上的每一轮派出去的子 Agent 用哪个模型，
 * 和后台活无关，所以放在“谁用哪个模型”里、紧挨新话题 */
const ConfigTab: React.FC<{ p: SettingsConfigPage; ops: Ops }> = ({ p, ops }) => {
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const one: boolean = p.more.length === 1;
  const assistWords: string = p.assist ? assistNow(p.assist) : '';
  return (
    <>
      {p.locked ? <p className="st-lead">{p.locked}</p> : null}
      <h3 className="st-h">用哪个模型</h3>
      <div className="st-list st-card">
        <Item label={p.topic.title} desc={leadNote(p.topic.note, topicEff)} eff={topicEff}>
          <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} />
        </Item>
        {p.topic.rows.filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
        {p.more.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} desc={one ? descOf(leadNote(p.more_note, r.when ?? ''), r.label) : undefined} />)}
        <RolesItems main={p.main} lead={p.lead} ops={ops} />
      </div>
      {one ? null : <Note text={p.more_note} />}
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
      {p.topic.trusted ? <Trusted items={p.topic.trusted} ops={ops} /> : null}
      {p.assist ? (
        <>
          <h3 className="st-h">后台活</h3>
          <div className="st-list st-card">
            <Item label={p.assist.title} desc={firstClause(leadNote(p.assist.note, assistEff))} eff={assistEff}
              extra={assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}>
              <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} />
            </Item>
          </div>
          <RecentSummary lines={recentLines(p.assist.recent, now)} />
        </>
      ) : null}
    </>
  );
};

const MainTab: React.FC<{ p: SettingsMainPage; ops: Ops }> = ({ p, ops }) => (
  <>
    <Top summary={p.summary} />
    <Rows
      rows={p.rows}
      ops={ops}
     
      head={p.harness ? <div className="st-r"><div className="st-l">Harness</div><div className="st-c"><div className="st-ro"><span className="st-val">{p.harness}</span></div></div></div> : undefined}
    />
    {p.more?.length ? (
      <>
        <h3 className="st-h">更多</h3>
        <Rows rows={p.more} ops={ops} />
      </>
    ) : null}
    <Note text={p.note} />
    <Note text={p.locked} />
  </>
);

const WsItem: React.FC<{ it: SettingsWorkspaceItem; page: SettingsWorkspacePage; ops: Ops; now: number }> = ({ it, page, ops, now }) => {
  const [edit, setEdit] = useState<boolean>(false);
  const [text, setText] = useState<string>(it.note ?? '');
  const [ask, setAsk] = useState<boolean>(false);
  const rid = `wsrm:${it.name}`;
  const id = `note:${it.name}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  const save = (): void => {
    setEdit(false);
    void ops.run(id, { what: 'note', workspace: it.name, note: text.trim() });
  };
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{it.name}</b>
        {it.tags.map((t) => <Tag key={t.text} tone={t.tone} text={t.text} />)}
        <span className="st-when">{it.used ? ago(it.used, now) : '还没用过'}</span>
        {it.removable && !ask ? <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button> : null}
      </div>
      {ask ? (
        <Confirm
          text="只是不再登记，目录不删"
          ok="确认移除"
          busy={ops.st[rid]?.phase === 'saving'}
          onOk={() => { setAsk(false); void ops.run(rid, { what: 'workspace_remove', workspace: it.name }); }}
          onNo={() => setAsk(false)}
        />
      ) : null}
      <Receipt s={ops.st[rid]} />
      <div className="st-path" title={it.path}>{it.path}</div>
      {page.notes ? (
        edit ? (
          <div className="st-edit">
            <input
              className="st-in-t"
              value={text}
              maxLength={page.note_length}
              autoFocus
              placeholder="写一句它是干什么的"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEdit(false); }}
            />
            <span className="st-cnt">{Array.from(text).length}/{page.note_length}</span>
            <button type="button" className="btn pri sm" onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => { setText(it.note ?? ''); setEdit(false); }}>取消</button>
          </div>
        ) : (
          <div className="st-use">
            <span className={it.note ? "st-usev" : "st-faint"}>{it.note ? `用途：${it.note}` : '还没写用途'}</span>
            <button type="button" className="st-link" disabled={busy} onClick={() => { setText(it.note ?? ''); setEdit(true); }}>改用途</button>
          </div>
        )
      ) : null}
      <Receipt s={s} />
    </div>
  );
};

const WorkspaceAdd: React.FC<{ p: SettingsWorkspacePage; ops: Ops }> = ({ p, ops }) => {
  const [path, setPath] = useState<string>('');
  const s: Phase | undefined = ops.st['ws:add'];
  const busy: boolean = s?.phase === 'saving';
  const ps: Phase | undefined = ops.st['ws:prune'];
  const missing: number = p.missing ?? 0;
  const add = (): void => {
    if (!path.trim()) return;
    void ops.run('ws:add', { what: 'workspace_add', path: path.trim() });
    setPath('');
  };
  return (
    <>
      <h3 className="st-h">添加工作区</h3>
      <div className="st-list">
        <div className="st-addr">
          <input className="st-in-t" value={path} maxLength={1000} disabled={busy} placeholder="绝对路径，或 设备别名:路径" aria-label="工作区路径"
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPath(e.target.value)}
            onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') add(); }} />
          <button type="button" className="btn pri" disabled={busy || !path.trim()} onClick={add}>添加</button>
        </div>
        {missing > 0 ? (
          <div className="st-addr st-prune">
            <span className="st-why">有 {missing} 个目录确认不存在</span>
            <button type="button" className="btn" disabled={ps?.phase === 'saving'} onClick={() => void ops.run('ws:prune', { what: 'workspace_prune' })}>移除不存在的（{missing}）</button>
          </div>
        ) : null}
      </div>
      <Receipt s={s} />
      <Receipt s={ps} />
    </>
  );
};

const WorkspaceTab: React.FC<{ p: SettingsWorkspacePage; ops: Ops }> = ({ p, ops }) => {
  const now: number = useTick(60000);
  return (
    <>
      <Top summary={p.summary} />
      <div className="st-list">
        {p.items.length ? p.items.map((it) => <WsItem key={it.name} it={it} page={p} ops={ops} now={now} />) : <div className="st-r st-tr"><span className="st-faint">还没有工作区</span></div>}
      </div>
      <WorkspaceAdd p={p} ops={ops} />
      <Note text={p.note} />
      <Note text="目录浏览请到飞书设置卡上用。" />
    </>
  );
};

const GroupRow: React.FC<{ g: SettingsGroupItem; ops: Ops }> = ({ g, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const s: Phase | undefined = ops.st[`group:${g.key}`];
  const busy: boolean = s?.phase === 'saving';
  const send = (on: boolean): void => {
    setAsk(false);
    void ops.run(`group:${g.key}`, { what: 'group', group: g.key, on });
  };
  const fid = `free:${g.key}`;
  const fs: Phase | undefined = ops.st[fid];
  const choices = g.free_choices ?? [];
  // 点了先照选的画，快照回来再以快照为准；没成功回到快照
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => setWant(null), [g.free_mode]);
  const mode: string | null = want !== null && fs?.phase !== 'failed' ? want : (g.free_mode ?? null);
  return (
    <div className="st-ws st-gr">
      <div className="st-wh">
        <b className="st-wn">{g.name}</b>
        {g.space ? <span className="st-tag">{g.space}</span> : null}
        {g.state ? <Tag tone={g.state.tone} text={g.state.text} /> : null}
        <span className="st-when">{g.free}</span>
        {g.switch === 'off' && !ask ? <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>停用</button> : null}
        {g.switch === 'on' ? <button type="button" className="btn sm" disabled={busy} onClick={() => send(true)}>启用</button> : null}
      </div>
      {ask ? (
        <div className="st-edit">
          <span className="st-usev">停用后只处理你的消息</span>
          <button type="button" className="btn sm danger" onClick={() => send(false)}>确认停用</button>
          <button type="button" className="btn sm st-quiet" onClick={() => setAsk(false)}>取消</button>
        </div>
      ) : null}
      <Receipt s={s} />
      {choices.length ? (
        <div className="st-use st-free">
          <span className="st-faint">免@</span>
          <div className="st-opts" role="radiogroup" aria-label="免@">
            {choices.map((o) => (
              <button key={o.value} title={o.text} type="button" role="radio" aria-checked={mode === o.value || (o.value === '' && mode === null)} disabled={fs?.phase === 'saving'}
                className={`st-opt sm${mode === o.value || (o.value === '' && mode === null) ? ' on' : ''}`}
                onClick={() => {
                  if (mode === o.value || (o.value === '' && mode === null)) return;
                  setWant(o.value);
                  void ops.run(fid, { what: 'free', group: g.key, mode: o.value });
                }}>{o.text}</button>
            ))}
          </div>
          {mode === 'some' || mode === 'all' ? <span className="st-faint">现在：{g.free}</span> : null}
        </div>
      ) : null}
      <Receipt s={fs} />
    </div>
  );
};

const GroupsTab: React.FC<{ p: SettingsGroupsPage; ops: Ops }> = ({ p, ops }) => (
  <>
    {p.summary ? <p className="st-lead">{p.summary}</p> : null}
    <div className="st-list st-card">
      {p.items.length ? p.items.map((g) => <GroupRow key={g.key} g={g} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">还没有群</span></div>}
    </div>
    <Eff text={sameWhen(p.items)} />
    <Note text="免@ 里“你和选中的人”“群里所有人”请到飞书设置卡上改。" />
  </>
);

/* ---------- 代答（v15）：开关、登录状态、问题、模型几行、白名单 ---------- */
const ContactRow: React.FC<{ c: SettingsProxyContact; ops: Ops }> = ({ c, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `contact:${c.key}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{c.name}</b>
        <span className="st-tag">{c.kind}</span>
        {c.from ? <span className="st-faint">来自 {c.from}</span> : null}
        {c.paused ? <Tag tone="neutral" text="已暂停" /> : null}
        {!ask ? (
          <span className="st-end st-acts2">
            <button type="button" className="st-link" disabled={busy} onClick={() => void ops.run(id, { what: 'proxy', op: c.paused ? 'resume' : 'pause', contact: c.key })}>{c.paused ? '恢复' : '暂停'}</button>
            <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>移除</button>
          </span>
        ) : null}
      </div>
      {ask ? <Confirm text={`把 ${c.name} 从白名单里移除？`} ok="确认移除" busy={busy} onOk={() => { setAsk(false); void ops.run(id, { what: 'proxy', op: 'remove', contact: c.key }); }} onNo={() => setAsk(false)} /> : null}
      <Receipt s={s} />
    </div>
  );
};

/** 代答的模型几行改的是代答的设置（proxy），不是配置页的行 */
const proxyMk = (row: SettingsRow, option: string): Record<string, unknown> => ({ what: 'proxy', op: 'row', kind: row.kind, option });

const ProxyToggle: React.FC<{ enabled: boolean; ops: Ops }> = ({ enabled, ops }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  return (
    <button type="button" className={`btn${enabled ? '' : ' pri'}`} disabled={s?.phase === 'saving'} onClick={() => void ops.run('proxy:toggle', { what: 'proxy', op: enabled ? 'disable' : 'enable' })}>
      {enabled ? '关闭代答' : '开启代答'}
    </button>
  );
};

const ProxyTab: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const probs: string[] = p.problems ?? [];
  const when: string = whenLine(p.rows);
  return (
    <>
      <div className="st-list st-card">
        <Item label="状态" desc={p.summary}><ProxyToggle enabled={p.enabled} ops={ops} /></Item>
        <Item label="网页登录" desc={p.login_ok ? '正常' : '要在飞书代答卡上扫码'}>
          {p.login_ok ? <i className="st-dot ok" aria-label="正常" /> : <FeishuLink feishu={feishu} text="去飞书处理" />}
        </Item>
        {p.rows.length ? (
          <Item label="代答话题的模型" desc={when ? '' : '新的联系人话题用它；已有的话题空闲时也换过去'} eff={when}>
            <ModelPicker title="代答话题的模型" rows={p.rows} layout={PROXY_LAYOUT} ops={ops} mk={proxyMk} eff={when} />
          </Item>
        ) : null}
      </div>
      <Receipt s={s} />
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}
      <h3 className="st-h">白名单</h3>
      <div className="st-list st-card">
        {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">白名单是空的</span></div>}
      </div>
      <Note text="按名字查找添加联系人、扫码登录在飞书代答卡上做。" />
    </>
  );
};

/* ---------- 搜索（T970，借 AgentDock 的设置中心）：跨页签列出命中的设置，各段照原样能直接改 ---------- */
const LOOK_LAYOUT: Partial<Record<SearchGroup['look'], string[][]>> = { topic: TOPIC_LAYOUT, main: MAIN_LAYOUT, lead: LEAD_LAYOUT, assist: ASSIST_LAYOUT, proxy: PROXY_LAYOUT };

const rowsOf = (items: SearchItem[]): SettingsRow[] => items.flatMap((it: SearchItem) => (it.kind === 'row' ? [it.row] : []));

const FoundGroup: React.FC<{ g: SearchGroup; ops: Ops; moreNote: string }> = ({ g, ops, moreNote }) => {
  const rows: SettingsRow[] = rowsOf(g.items);
  const layout: string[][] | undefined = LOOK_LAYOUT[g.look];
  let body: React.ReactNode = null;
  if (layout) {
    const model: SettingsRow[] = rows.filter(isModelRow);
    const eff: string = whenLine(model);
    body = (
      <div className="st-list st-card">
        {model.length ? (
          <Item label={g.title} eff={eff}>
            <ModelPicker title={`${g.title}的模型`} rows={model} layout={layout} ops={ops} eff={eff} mk={g.look === 'proxy' ? proxyMk : undefined} />
          </Item>
        ) : null}
        {rows.filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
      </div>
    );
  } else if (g.look === 'line') {
    body = <div className="st-list st-card">{rows.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} desc={descOf(leadNote(moreNote, r.when ?? ''), r.label)} />)}</div>;
  } else if (g.look === 'groups') {
    const groups = g.items.flatMap((it: SearchItem) => (it.kind === 'group' ? [it.group] : []));
    body = (
      <>
        <div className="st-list st-card">{groups.map((x) => <GroupRow key={x.key} g={x} ops={ops} />)}</div>
        <Eff text={sameWhen(groups)} />
      </>
    );
  } else if (g.look === 'contacts') {
    body = <div className="st-list st-card">{g.items.flatMap((it: SearchItem) => (it.kind === 'contact' ? [<ContactRow key={it.key} c={it.contact} ops={ops} />] : []))}</div>;
  } else if (g.look === 'proxy-switch') {
    const on: boolean = g.items.some((it: SearchItem) => it.kind === 'switch' && it.on);
    body = (
      <div className="st-list st-card">
        <Item label="代答" desc={on ? '开着' : '关着'}><ProxyToggle enabled={on} ops={ops} /></Item>
        <Receipt s={ops.st['proxy:toggle']} />
      </div>
    );
  }
  return (
    <section className="st-sec">
      <h3 className="st-h"><span className="st-crumb">{g.tabLabel} ·</span> {g.title}</h3>
      {body}
    </section>
  );
};

const SearchResults: React.FC<{ found: SearchGroup[]; q: string; ops: Ops; moreNote: string }> = ({ found, q, ops, moreNote }) => {
  const n: number = found.reduce((a: number, g: SearchGroup) => a + g.items.length, 0);
  if (!n) {
    return (
      <div className="st-empty">
        <p>没有找到「{q.trim()}」</p>
        <p className="st-faint">按设置的名字（Harness、模型、免@）、当前值（Opus、关闭）或生效时机（下一轮、马上）搜</p>
      </div>
    );
  }
  return (
    <>
      <p className="st-found">找到 {n} 项，改了马上保存；清空搜索回到原来的页</p>
      {found.map((g: SearchGroup) => <FoundGroup key={g.id} g={g} ops={ops} moreNote={moreNote} />)}
    </>
  );
};

/** 顶上的搜索框：/ 聚焦，Esc 清空 */
const SearchBox: React.FC<{ q: string; onChange: (v: string) => void }> = ({ q, onChange }) => {
  const box = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const t = e.target as HTMLElement | null;
      const typing: boolean = !!t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName));
      if (e.key === '/' && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        box.current?.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  return (
    <label className="st-search">
      <Search aria-hidden="true" />
      <input
        ref={box}
        type="search"
        value={q}
        placeholder="搜索设置"
        aria-label="搜索设置：名字、说明、当前值或生效时机"
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Escape') {
            onChange('');
            (e.target as HTMLInputElement).blur();
          }
        }}
      />
      {q ? <button type="button" className="st-clear" aria-label="清空搜索" onClick={() => onChange('')}><X aria-hidden="true" /></button> : <kbd>/</kbd>}
    </label>
  );
};

/** 自托管构建才有的“已登录的浏览器”（妙搭上不渲染，也不会加载这一块） */
const SessionsPanel = lazy(() => import('@client/src/selfhost/SessionsPanel'));

const Body: React.FC<{ data: SettingsData; tab: string; ops: Ops }> = ({ data, tab, ops }) => {
  const page = (data as unknown as Record<string, unknown>)[tab];
  const f: string = data.feishu;
  if (isErr(page)) return <ErrorPage error={page.error} />;
  if (!page) return <ErrorPage error="这一页 Covey 还没推过来" />;
  switch (tab) {
    case 'config': return <ConfigTab p={page as SettingsConfigPage} ops={ops} />;
    case 'topic': return <TopicTab p={page as SettingsTopicPage} ops={ops} />;
    case 'main': return <MainTab p={page as SettingsMainPage} ops={ops} />;
    case 'workspace': return <WorkspaceTab p={page as SettingsWorkspacePage} ops={ops} />;
    case 'groups': return <GroupsTab p={page as SettingsGroupsPage} ops={ops} />;
    case 'proxy': return <ProxyTab p={page as SettingsProxyPage} ops={ops} feishu={f} />;
    default: return <ErrorPage error="这一页网页还不会画" />;
  }
};

/** 「记忆」页签（v37）：Covey 推了主记忆（key memory）且开着才有，排在「配置」后面；数据不在 settings 条目里，自己取 */
const MEMORY_TAB = { key: 'memory', label: '记忆' };

const SettingsPage: React.FC = () => {
  const { tab } = useParams<{ tab: string }>();
  const q = useSettings();
  const mem = useMemoryMode();
  const ops: Ops = useOps();
  const snap = q.data ?? null;
  const [query, setQuery] = useState<string>('');
  // v43：记忆搬到了记忆中心（/memory），设置页不再有「记忆」页签；旧 Covey（只推 v37 的 memory）照旧
  const memoryOn: boolean = mem.mode === 'v37';
  // 「更新」（v39）：Covey 认 upgrade 操作、也推过版本条目才有，排在最后
  const upgradable: boolean = canDo(snap?.data.ops, 'upgrade');
  const up = useUpgrade(upgradable);
  const upgradeShown: boolean = upgradeOn(snap?.data.ops, up.data);
  // v43：Covey 推了 repos 就把「工作区」换成「仓库」（旧 Covey 照旧）；T985：「常用路径」「设备」两页搬去「记忆」页的「路径与设备」，这里不画
  const covTabs: { key: string; label: string }[] = snap ? settingsTabsLeft(RP.tabsWithRepos(snap.data.tabs, snap.data)) : [];
  const base: { key: string; label: string }[] = snap
    ? (memoryOn ? [...covTabs.slice(0, 1), MEMORY_TAB, ...covTabs.slice(1)] : covTabs)
    : [];
  // 「账号与额度」（v42）：Covey 认 quota_refresh 操作、也推了来源才有，排在「更新」前
  const quotable: boolean = canDo(snap?.data.ops, 'quota_refresh');
  const qt = useQuota(quotable);
  const quotaShown: boolean = quotaOn(snap?.data.ops, qt.data);
  const withQuota: { key: string; label: string }[] = quotaShown ? [...base, QUOTA_TAB] : base;
  const tabs: { key: string; label: string }[] = upgradeShown ? [...withQuota, UPGRADE_TAB] : withQuota;
  const qMark: boolean = quotaShown && !!capsuleOf(qt.data?.data);
  const mark: boolean = !!upgradeMark(up.data?.data);
  const first: string | undefined = tabs[0]?.key;
  const searchable: SearchGroup[] = useMemo(() => (snap ? searchGroups(snap.data, tabs) : []), [snap, tabs]);
  const searching: boolean = query.trim().length > 0;
  const found: SearchGroup[] = useMemo(() => filterGroups(searchable, query), [searchable, query]);
  const counts: Record<string, number> = countByTab(found);
  const moreNote: string = snap && snap.data.config && !('error' in snap.data.config) ? snap.data.config.more_note : '';
  // 「记忆」「更新」要等各自的数据取回来再判断有没有，免得刷新时先被跳到第一页
  // 旧地址 /settings/repos（仓库模式下的 /settings/workspace）、/settings/nodes、/settings/devices 跳到「记忆」页的「路径与设备」（T985）
  const moved: string | null = movedTo(tab, !!snap && RP.reposMode(snap.data));
  if (moved) return <Navigate to={moved} replace />;
  if (tab === MEMORY_TAB.key && mem.mode === 'v43') return <Navigate to="/memory" replace />;
  const waiting: boolean = (tab === MEMORY_TAB.key && mem.mode === 'loading') || (tab === UPGRADE_TAB.key && upgradable && up.isLoading) || (tab === QUOTA_TAB.key && quotable && (qt.isLoading || (qt.isError && !qt.data)));
  if (snap && first && !waiting && (!tab || !tabs.some((t) => t.key === tab))) return <Navigate to={`/settings/${first}`} replace />;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="设置" />
      <div className="st-wrap">
        {/* T970 A 版：左侧分类（搜索框在上面）+ 右侧内容，各页同一个宽度 */}
        <div className="st-in st-a">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <>
              <aside className="st-side">
                <SearchBox q={query} onChange={setQuery} />
                <nav className="st-nav" aria-label="设置分类">
                  {tabs.map((t) => (
                    <NavLink key={t.key} to={`/settings/${t.key}`} onClick={() => setQuery('')}
                      className={({ isActive }) => ['st-nv', isActive && !searching ? 'on' : '', searching && !counts[t.key] ? 'dim' : ''].filter(Boolean).join(' ')}>
                      <span className="st-nv-t">{t.label}</span>
                      {searching && counts[t.key] ? <span className="st-tabn">{counts[t.key]}</span> : null}
                      {t.key === UPGRADE_TAB.key && mark ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                      {t.key === QUOTA_TAB.key && qMark ? <i className="q-tabdot" aria-label="有号要处理" /> : null}
                    </NavLink>
                  ))}
                </nav>
              </aside>
              <div className="st-body">
                {searching ? <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} />
                  : tab === MEMORY_TAB.key ? <MainMemory /> : tab === UPGRADE_TAB.key ? <UpgradePanel /> : tab === QUOTA_TAB.key ? <QuotaPanel /> : (
                    <>
                      <h2 className="st-ph">{tabs.find((t) => t.key === tab)?.label ?? ''}</h2>
                      <Body data={snap.data} tab={tab ?? ''} ops={ops} />
                    </>
                  )}
                {SELFHOST && tab === 'config' && !searching ? <Suspense fallback={null}><SessionsPanel /></Suspense> : null}
              </div>
            </>
          ) : (
            <div className="st-empty">
              <p>Covey 还没推送设置（需要部署新版 Covey）</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
export default SettingsPage;
