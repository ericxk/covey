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

/** 辅助模型：Harness（自动跟随管家、各 Harness、不用模型），选了 Harness 再有供应商、模型、思考预算；说明，现在实际用的，后台活最近一次 */
const AssistSection: React.FC<{ p: SettingsConfigAssist; ops: Ops }> = ({ p, ops }) => {
  const now: number = Math.floor(useTick(30000));
  return (
    <section className="st-sec st-assist">
      <h3 className="st-h">{p.title}</h3>
      <Grid rows={p.rows} layout={ASSIST_LAYOUT} ops={ops} />
      <Eff text={whenLine(p.rows)} />
      <Note text={p.note} />
      {p.words ? <p className="st-note st-now">{p.words}</p> : null}
      <RecentTable lines={recentLines(p.recent, now)} />
    </section>
  );
};

/** 一行设置（标签和一句说明在左，控件在右）：「其他」里这种单独一项用它，不用格子。点了先照选的画，快照回来以快照为准 */
const LineView: React.FC<{ row: SettingsRow; ops: Ops; desc?: string }> = ({ row, ops, desc }) => {
  const s: Phase | undefined = ops.st[row.key];
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
  }, [row.current, s?.phase]);
  // 同格子：点了马上照选的画，不转圈、不锁；有了结果以快照为准，没成功回到快照的值
  const shown: SettingsRow = want !== null ? { ...row, current: want, text: row.options.find((o) => o.value === want)?.text ?? row.text } : row;
  return (
    <div className="st-line">
      <div className="st-line-t">
        <div className="st-line-l">{row.label}</div>
        {desc ? <div className="st-line-d">{desc}</div> : null}
        {row.when ? <div className="st-line-d st-line-eff"><Clock aria-hidden="true" />{row.when}</div> : null}
      </div>
      <div className="st-line-c">
        {row.editable ? (
          <Choice compact row={shown} busy={false} onPick={(v: string) => { setWant(v); void ops.run(row.key, { what: 'row', kind: row.kind, option: v }); }} />
        ) : <span className="st-one" title={`${row.text}（网页上只读，在飞书设置卡上改）`}>{row.text}</span>}
        <Receipt s={s} cell />
      </div>
    </div>
  );
};

/** 说明开头重复了标签（“子 Agent 对所有……”）就去掉，放在标签下面不念两遍 */
const descOf = (note: string, label: string): string => (note.startsWith(label) ? note.slice(label.length).trim() : note);

/** 管家和负责人：T982 起两者用同一套配置，新版 Covey 只推 main 一段（标题“管家和负责人”，说明在 main.note），画成一组格子；
 * 旧版 Covey 还推 lead 时照 T970 画成一段两块（左边角色名，右边它的格子） */
const RolesSection: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops }> = ({ main, lead, ops }) => {
  if (!main && !lead) return null;
  const notes: string[] = [main?.note ?? '', lead?.note ?? ''].filter((t: string) => !!t);
  if (main && !lead) {
    return (
      <section className="st-sec">
        <h3 className="st-h">{main.title}</h3>
        <Grid rows={main.rows} layout={MAIN_LAYOUT} ops={ops} />
        <Eff text={whenLine(main.rows)} />
        {notes.map((t: string) => <Note key={t} text={t} />)}
      </section>
    );
  }
  const title: string = main && lead ? '管家与负责人' : main ? main.title : (lead?.title ?? '');
  return (
    <section className="st-sec">
      <h3 className="st-h">{title}</h3>
      <div className="st-list st-roles">
        {main ? (
          <div className="st-role">
            <div className="st-role-l">管家</div>
            <div className="st-role-c"><Grid bare rows={main.rows} layout={MAIN_LAYOUT} ops={ops} /></div>
          </div>
        ) : null}
        {lead ? (
          <div className="st-role">
            <div className="st-role-l">负责人</div>
            <div className="st-role-c"><Grid bare rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} /></div>
          </div>
        ) : null}
      </div>
      <Eff text={whenLine([...(main?.rows ?? []), ...(lead?.rows ?? [])])} />
      {notes.map((t: string) => <Note key={t} text={t} />)}
    </section>
  );
};

/** 配置（v22）：和飞书设置卡的「配置」同几项；卡片一次只展开一段（放不下），网页各段都展开。
 * T970：顶上的概况不再写（下面各段就是），「更多」改叫「其他」、一项一行；T982：管家和负责人同一套配置，一段一组格子 */
const ConfigTab: React.FC<{ p: SettingsConfigPage; ops: Ops }> = ({ p, ops }) => {
  const one: boolean = p.more.length === 1;
  return (
    <>
      {p.locked ? <p className="st-lock">{p.locked}</p> : null}
      <section className="st-sec">
        <h3 className="st-h">{p.topic.title}</h3>
        <Grid rows={p.topic.rows} layout={TOPIC_LAYOUT} ops={ops} />
        <Eff text={whenLine(p.topic.rows)} />
        <Note text={p.topic.note} />
        {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
        {p.topic.trusted ? <Trusted items={p.topic.trusted} ops={ops} /> : null}
      </section>
      <RolesSection main={p.main} lead={p.lead} ops={ops} />
      {p.assist ? <AssistSection p={p.assist} ops={ops} /> : null}
      {p.more.length ? (
        <section className="st-sec">
          <h3 className="st-h">其他</h3>
          <div className="st-list">
            {p.more.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} desc={one ? descOf(p.more_note, r.label) : undefined} />)}
          </div>
          {one ? null : <Note text={p.more_note} />}
        </section>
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
    <Top summary={p.summary} />
    <div className="st-list">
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
      <Top summary={p.summary} extra={<ProxyToggle enabled={p.enabled} ops={ops} />} />
      <Receipt s={s} />
      <div className="st-login">
        <i className={`st-dot ${p.login_ok ? 'ok' : 'tight'}`} aria-hidden="true" />
        <span className={p.login_ok ? 'st-usev' : 'st-warn'}>{p.login_ok ? '网页登录正常' : '网页登录要在飞书代答卡上扫码'}</span>
        {p.login_ok ? null : <FeishuLink feishu={feishu} text="去飞书处理" />}
      </div>
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}
      {p.rows.length ? (
        <section className="st-sec">
          <h3 className="st-h">代答话题的模型</h3>
          <Grid rows={p.rows} layout={PROXY_LAYOUT} ops={ops} mk={proxyMk} />
          {when ? <Eff text={when} /> : <Note text="新的联系人话题用它；已有的话题空闲时也换过去。" />}
        </section>
      ) : null}
      <section className="st-sec">
        <h3 className="st-h">白名单</h3>
        <div className="st-list">
          {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">白名单是空的</span></div>}
        </div>
        <Note text="按名字查找添加联系人、扫码登录在飞书代答卡上做。" />
      </section>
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
    body = (
      <>
        <Grid rows={rows} layout={layout} ops={ops} mk={g.look === 'proxy' ? proxyMk : undefined} />
        <Eff text={whenLine(rows)} />
      </>
    );
  } else if (g.look === 'line') {
    body = <div className="st-list">{rows.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} desc={descOf(moreNote, r.label)} />)}</div>;
  } else if (g.look === 'groups') {
    const groups = g.items.flatMap((it: SearchItem) => (it.kind === 'group' ? [it.group] : []));
    body = (
      <>
        <div className="st-list">{groups.map((x) => <GroupRow key={x.key} g={x} ops={ops} />)}</div>
        <Eff text={sameWhen(groups)} />
      </>
    );
  } else if (g.look === 'contacts') {
    body = <div className="st-list">{g.items.flatMap((it: SearchItem) => (it.kind === 'contact' ? [<ContactRow key={it.key} c={it.contact} ops={ops} />] : []))}</div>;
  } else if (g.look === 'proxy-switch') {
    const on: boolean = g.items.some((it: SearchItem) => it.kind === 'switch' && it.on);
    body = (
      <div className="st-list">
        <div className="st-line">
          <div className="st-line-t"><div className="st-line-l">代答</div><div className="st-line-d">{on ? '开着' : '关着'}</div></div>
          <ProxyToggle enabled={on} ops={ops} />
        </div>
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
        {/* T970：各页签同一个宽度（以前配置、记忆、额度 1000，别的 780） */}
        <div className="st-in">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <>
              <div className="st-head">
                <nav className="st-tabs" aria-label="设置分页">
                  {tabs.map((t) => (
                    <NavLink key={t.key} to={`/settings/${t.key}`} onClick={() => setQuery('')}
                      className={({ isActive }) => [isActive && !searching ? 'on' : '', searching && !counts[t.key] ? 'dim' : ''].filter(Boolean).join(' ')}>
                      {t.label}
                      {searching && counts[t.key] ? <span className="st-tabn">{counts[t.key]}</span> : null}
                      {t.key === UPGRADE_TAB.key && mark ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                      {t.key === QUOTA_TAB.key && qMark ? <i className="q-tabdot" aria-label="有号要处理" /> : null}
                    </NavLink>
                  ))}
                </nav>
                <SearchBox q={query} onChange={setQuery} />
              </div>
              {searching ? <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} />
                : tab === MEMORY_TAB.key ? <MainMemory /> : tab === UPGRADE_TAB.key ? <UpgradePanel /> : tab === QUOTA_TAB.key ? <QuotaPanel /> : <Body data={snap.data} tab={tab ?? ''} ops={ops} />}
            </>
          ) : (
            <div className="st-empty">
              <p>Covey 还没推送设置（需要部署新版 Covey）</p>
            </div>
          )}
          {/* 自托管的“已登录的浏览器”只放在配置页末尾，不再每个页签都挂一份 */}
          {SELFHOST && tab === 'config' && !searching ? <Suspense fallback={null}><SessionsPanel /></Suspense> : null}
        </div>
      </div>
    </div>
  );
};
export default SettingsPage;
