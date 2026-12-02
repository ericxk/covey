import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, NavLink, useLocation, useParams } from 'react-router-dom';
import { Clock, ExternalLink, Search, X } from 'lucide-react';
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
import { useMemoryMode, useQuota, useSchedules, useSettings, useUpgrade } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { SettingsHome } from './SettingsHome';
import { schedulesOn } from './schedules';
import { MainMemory } from './MainMemory';
import { UsagePanel } from './UsagePage';
import { UpgradePanel } from './Upgrade';
import { QuotaPanel } from './Quota';
import { QUOTA_TAB, capsuleOf, quotaOn } from './quota';
import { UPGRADE_TAB, upgradeMark, upgradeOn } from './upgrade';
import { canDo } from './v34';
import { Head } from './Shell';
import { ago } from './topicText';
import { useTick } from './ui';
import { pickKind } from './launch';
import * as RP from './reposPage';
import { MEMORY_TAB, WORKSPACE_TAB, memoryPending, movedTo, settingsTabs, settingsTabsLeft, withSearch, workspaceOn, workspacePending } from './pathsDevices';
import { Confirm, Note, Receipt, useOps, type Ops, type Phase } from './settingsOps';
import { MemoryPane } from './MemoryCenter';
import { WorkspacePane } from './Workspace';
import { recentLines, type RecentLine } from './assistRecent';
import { countByTab, filterGroups, sameWhen, searchGroups, whenLine, type SearchGroup, type SearchItem } from './settingsSearch';
import './settings.css';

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

const RowView: React.FC<{ row: SettingsRow; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; cell?: boolean; stale?: boolean; onPicked?: (row: SettingsRow, option: string) => void }> = ({ row, ops, mk, cell, stale, onPicked }) => {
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
              onPicked?.(row, v);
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
const Grid: React.FC<{ rows: SettingsRow[]; layout: string[][]; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; bare?: boolean; ahead?: boolean; onPicked?: (row: SettingsRow, option: string) => void }> = ({ rows, layout, ops, mk, bare, ahead, onPicked }) => {
  const by: Record<string, SettingsRow> = {};
  rows.forEach((r: SettingsRow) => { by[r.key] = r; });
  const known: Set<string> = new Set(layout.flat());
  const groups: SettingsRow[][] = layout.map((g: string[]) => g.filter((k: string) => by[k]).map((k: string) => by[k])).filter((g: SettingsRow[]) => g.length);
  const rest: SettingsRow[] = rows.filter((r: SettingsRow) => !known.has(r.key));
  if (rest.length) groups.push(rest);
  if (!groups.length) return null;
  const body = groups.map((g: SettingsRow[]) => (
    <div key={g[0].key} className={`st-gr cfg n${Math.min(g.length, 4)}`}>
      {g.map((r: SettingsRow, i: number) => <RowView key={r.key} row={r} ops={ops} mk={mk} cell stale={!ahead && linked(g, i, ops)} onPicked={onPicked} />)}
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


/** 生效时机（T970）：一组设置下面一行灰字，前面一个小钟；Covey 推了 when 才有（settingsSearch.whenLine 拼这一句） */
const Eff: React.FC<{ text: string }> = ({ text }) => (text ? <p className="st-eff"><Clock aria-hidden="true" />{text}</p> : null);

const ErrorPage: React.FC<{ error: string }> = ({ error }) => (
  <div className="st-empty">
    <p>{error}</p>
  </div>
);
const isErr = (p: unknown): p is SettingsError => !!p && typeof p === 'object' && typeof (p as SettingsError).error === 'string';
/** 代答页推来了、读得出来（模型页的代答一行用它的 rows） */
const isProxyPage = (p: unknown): p is SettingsProxyPage => !!p && typeof p === 'object' && !isErr(p) && Array.isArray((p as SettingsProxyPage).rows);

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

/** 辅助模型最近一次（T1001：常开，不再要点一下才展开）：分流、整理专项、记忆自己长各一行，名字、结果（连原因和兜底）、耗时、
 * 时间；用了谁放在悬停提示里。橙字是没成但有兜底（超时按新开处理），红字要处理，灰字没调模型 */
const RecentRuns: React.FC<{ lines: RecentLine[] }> = ({ lines }) =>
  lines.length ? (
    <div className="st-runs" role="table" aria-label="辅助模型最近一次">
      {lines.map((x: RecentLine) => (
        <div key={x.key} className={`st-run ${x.tone}`} role="row" title={x.who !== '—' ? `用了 ${x.who}` : undefined}>
          <span className="st-run-f" role="cell">{x.feature}</span>
          <span className={`st-run-o ${x.tone}`} role="cell">{x.result}</span>
          <span className="st-run-t" role="cell">{x.took}</span>
          <span className="st-run-a" role="cell">{x.when}</span>
        </div>
      ))}
    </div>
  ) : <div className="st-runs"><span className="st-faint">还没调过模型</span></div>;

/* ---------- A 版（T970，主人在三版样张里选的：像 Linear、ChatGPT、Open WebUI）：段名在卡片外，卡片里一行一项，
 * 名字、说明、生效时机在左，控件在右；“谁用哪个模型”一行一颗按钮，点开弹层里是原来的联动格子 ---------- */

/** 卡片里的一行（T1001，借 Magpie）：名字在左、控件在右；说明不挂在行上，放进名字的悬停提示（hint）；生效时机只在保存后的回执
 * 和弹层底部说一次。desc 只给名字看不出管什么的那几行写一短句（辅助模型：分流、整理专项、记忆自己长），状态行写当前状况 */
const Item: React.FC<{ label: string; hint?: string; desc?: React.ReactNode; tone?: string; extra?: React.ReactNode; children?: React.ReactNode }> = ({ label, hint, desc, tone, extra, children }) => (
  <div className="st-item">
    <div className="st-item-t">
      <div className="st-item-l" title={hint || undefined}>{label}</div>
      {desc ? <div className={`st-item-d${tone ? ` ${tone}` : ''}`}>{desc}</div> : null}
      {extra}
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

/** 行上显示的名字比 Covey 推的短的几项：子 Agent 只在用 Claude Code 时才有（T1001），不用再写 Claude Code */
const SHORT_LABEL: Record<string, string> = { subagent: '子 Agent' };

/** 一行设置（子 Agent 这类单独一项）：说明和生效时机都进名字的悬停提示 */
const LineView: React.FC<{ row: SettingsRow; ops: Ops; hint?: string }> = ({ row, ops, hint }) => (
  <Item label={SHORT_LABEL[row.key] ?? row.label} hint={[hint, row.when ? `生效：${row.when}` : ''].filter(Boolean).join('；')}><SelectControl row={row} ops={ops} /></Item>
);

/** 模型那几行（Harness、供应商、模型、思考预算）和别的行分开 */
const isModelRow = (r: SettingsRow): boolean => role(r.key) !== '';

/** next（T1001）里每个 Harness 的行只留弹层里画的那几行：新话题只要模型那几行，管家和负责人连压缩阈值 */
const pickRows = (next: Record<string, SettingsRow[]> | undefined, keep: (r: SettingsRow) => boolean): Record<string, SettingsRow[]> | undefined =>
  next ? Object.fromEntries(Object.entries(next).map(([k, rows]: [string, SettingsRow[]]) => [k, rows.filter(keep)])) : undefined;
const modelRowsOf = (next: Record<string, SettingsRow[]> | undefined): Record<string, SettingsRow[]> | undefined => pickRows(next, isModelRow);
const inPickerOf = (next: Record<string, SettingsRow[]> | undefined): Record<string, SettingsRow[]> | undefined =>
  pickRows(next, (r: SettingsRow) => isModelRow(r) || r.key === 'compact');

/** 选模型：按钮上写 Harness · 模型 · 思考预算，点开弹层里是原来的联动格子（Harness → 供应商 → 模型 → 思考预算），点外面或 Esc 收起 */
const ModelPicker: React.FC<{ title: string; rows: SettingsRow[]; layout: string[][]; ops: Ops; eff?: string; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; next?: Record<string, SettingsRow[]> }> = ({ title, rows: pushed, layout, ops, eff, mk, next }) => {
  const [open, setOpen] = useState<boolean>(false);
  // 换 Harness（T1001）：Covey 推来的 next 里有这个 Harness 选了以后的整组行，点了马上换上，不等保存和推送；
  // 推来的快照里 Harness 已经是它了，或这次保存没成，就回到快照
  const [ahead, setAhead] = useState<{ key: string; option: string; rows: SettingsRow[] } | null>(null);
  const aheadOn: boolean = !!ahead && pushed.find((r: SettingsRow) => r.key === ahead.key)?.current !== ahead.option
    && ops.st[ahead.key]?.phase !== 'failed';
  useEffect(() => {
    if (ahead && !aheadOn) setAhead(null);
  }, [ahead, aheadOn]);
  const rows: SettingsRow[] = aheadOn && ahead ? ahead.rows : pushed;
  const picked = (row: SettingsRow, option: string): void => {
    const found: SettingsRow[] | undefined = role(row.key) === 'harness' ? next?.[option] : undefined;
    setAhead(found ? { key: row.key, option, rows: found } : null);
  };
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
  // 管家和负责人的压缩阈值收在它的弹层里（T1001），按钮上写一段“压缩 30 万”
  const compact: SettingsRow | undefined = rows.find((x: SettingsRow) => x.key === 'compact');
  const modelText: string = of('model')?.text ?? '';
  const rawEffort: string = of('effort')?.text ?? '';
  // 模型与思考预算同为“跟上次一样: …”时，按钮上只保留一次前缀，避免重复
  const effortText: string = /^跟上次一样[:：]\s*/u.test(modelText) ? rawEffort.replace(/^跟上次一样[:：]\s*/u, '') : rawEffort;
  const rest: string[] = [modelText, effortText, compact ? `压缩 ${compact.text}` : ''].filter((t: string) => t.length > 0);
  const saving: boolean = rows.some((r: SettingsRow) => ops.st[r.key]?.phase === 'saving');
  const bad: Phase | undefined = rows.map((r: SettingsRow) => ops.st[r.key]).find((x: Phase | undefined) => x?.phase === 'failed' || x?.phase === 'late');
  return (
    <div className="st-pickw" ref={box}>
      <button type="button" className={`st-pick${open ? ' on' : ''}`} aria-expanded={open} aria-label={`${title}：${[head, ...rest].join('，')}`} onClick={() => setOpen(!open)}>
        <b>{head}</b>
        {rest.map((t: string, i: number) => <span key={`${i}-${t}`} className="st-pick-r"><i>·</i>{t}</span>)}
        {saving ? <em className="st-pick-s">保存中</em> : null}
      </button>
      {/* 手机上弹层是贴底的一张卡（T1022），后面一层遮罩：点遮罩收起，不再浮在别的设置项上面 */}
      {open ? <div className="st-scrim" aria-hidden="true" onClick={() => setOpen(false)} /> : null}
      {open ? (
        <div className="st-popx" role="dialog" aria-label={title}>
          <div className="st-popx-h">{title}</div>
          <Grid rows={rows} layout={layout} ops={ops} mk={mk} ahead={aheadOn} onPicked={picked} />
          <Eff text={eff ?? ''} />
        </div>
      ) : null}
      {!open && bad ? <Receipt s={bad} cell /> : null}
    </div>
  );
};

/** 管家和负责人：T982 起两者用同一套配置，新版 Covey 只推 main 一段；旧版 Covey 还推 lead 时多一行“专项负责人”；
 * 压缩阈值紧跟在它们后面（讲的是管家的会话） */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops; next?: Record<string, SettingsRow[]> }> = ({ main, lead, ops, next }) => {
  // 压缩阈值（T1001）收进管家和负责人的弹层，按钮上写“压缩 30 万”；别的不是模型的行（旧版 Covey 推的）照旧单独一行
  const inPicker = (r: SettingsRow): boolean => isModelRow(r) || r.key === 'compact';
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(inPicker);
  const mainEff: string = whenLine(mainModel);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item label={main.title} hint={main.note}>
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} next={next} />
        </Item>
      ) : null}
      {lead && lead.rows.length ? (
        <Item label={lead.title} hint={lead.note}>
          <ModelPicker title={`${lead.title}的模型`} rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} eff={leadEff} />
        </Item>
      ) : null}
      {(main?.rows ?? []).filter((r: SettingsRow) => !inPicker(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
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

/** 辅助模型名字旁边那一短句：它管哪几件事（只写名字，怎么挑在悬停提示里） */
const ASSIST_FOR = '分流、整理专项、自动记记忆';

/** 「模型」（原「配置」，T1001 改名：设置里不再套一个配置）：谁用哪个模型，一张卡一行一个角色——新话题、子 Agent（只在用
 * Claude Code 时 Covey 才推）、管家和负责人（压缩阈值在它的弹层里）、代答（代答页挪过来，有代答才有）、辅助模型（下面常开
 * 最近一次）。每行只有名字和按钮：说明进悬停提示，生效时机在保存回执和弹层底部 */
const ConfigTab: React.FC<{ p: SettingsConfigPage; proxy?: SettingsProxyPage; ops: Ops }> = ({ p, proxy, ops }) => {
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const proxyRows: SettingsRow[] = proxy?.rows ?? [];
  const proxyEff: string = whenLine(proxyRows);
  const assistWords: string = p.assist ? assistNow(p.assist) : '';
  return (
    <>
      <div className="st-list st-card">
        <Item label={p.topic.title} hint={p.topic.note}>
          <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} next={modelRowsOf(p.next?.topic)} />
        </Item>
        {p.topic.rows.filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
        {p.more.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} hint={p.more_note} />)}
        <RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />
        {proxyRows.length ? (
          <Item label="代答" hint="新联系人立即生效，已有对话空闲时切换">
            <ModelPicker title="代答话题的模型" rows={proxyRows} layout={PROXY_LAYOUT} ops={ops} mk={proxyMk} eff={proxyEff} next={proxy?.next} />
          </Item>
        ) : null}
        {p.assist ? (
          <>
            <Item label={p.assist.title} hint={p.assist.note} desc={ASSIST_FOR}
              extra={assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}>
              <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} next={p.next?.assist} />
            </Item>
            <RecentRuns lines={recentLines(p.assist.recent, now)} />
          </>
        ) : null}
      </div>
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
      {p.topic.trusted ? <Trusted items={p.topic.trusted} ops={ops} /> : null}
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
          text="仅从列表移除，不会删除本地目录"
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
              placeholder="简述用途"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEdit(false); }}
            />
            <span className="st-cnt">{Array.from(text).length}/{page.note_length}</span>
            <button type="button" className="btn pri sm" onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => { setText(it.note ?? ''); setEdit(false); }}>取消</button>
          </div>
        ) : (
          <div className="st-use">
            <span className={it.note ? "st-usev" : "st-faint"}>{it.note ? `用途：${it.note}` : '未填写用途'}</span>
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
        {c.kind !== '私聊' ? <span className="st-tag">{c.kind}</span> : null}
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

/** 代答的开关（T1001）：开启直接开；关闭先确认一句后果。搜索结果里的代答一段也用它 */
const ProxyToggle: React.FC<{ enabled: boolean; ops: Ops }> = ({ enabled, ops }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const [ask, setAsk] = useState<boolean>(false);
  const send = (on: boolean): void => {
    setAsk(false);
    void ops.run('proxy:toggle', { what: 'proxy', op: on ? 'enable' : 'disable' });
  };
  if (ask) {
    return <Confirm text="关掉后新消息不再代答，白名单保留" ok="关闭代答" busy={s?.phase === 'saving'} onOk={() => send(false)} onNo={() => setAsk(false)} />;
  }
  return (
    <button type="button" role="switch" aria-checked={enabled} aria-label={enabled ? '关闭代答' : '开启代答'} title={enabled ? '关闭代答' : '开启代答'}
      className={`st-switch${enabled ? ' on' : ''}`} disabled={s?.phase === 'saving'} onClick={() => (enabled ? setAsk(true) : send(true))}>
      <i aria-hidden="true" />
    </button>
  );
};

/** 代答一行的状况：开着 · 白名单 7 · 暂停 1 · 记在群「代答」 */
const proxyLine = (p: SettingsProxyPage): string => {
  const paused: number = p.contacts.filter((c: SettingsProxyContact) => c.paused).length;
  return [p.enabled ? '开着' : '关着', `白名单 ${p.contacts.length}`, paused ? `暂停 ${paused}` : '', p.enabled && p.group ? `记在群「${p.group}」` : '']
    .filter(Boolean).join(' · ');
};

/** 登录一行：已登录（绿点）；未登录（橙字，回复发不出去）；还没查过。旧版 Covey 只推 login_ok */
const loginOf = (p: SettingsProxyPage): 'ok' | 'out' | 'unknown' => p.login ?? (p.login_ok ? 'ok' : 'unknown');

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** 白名单顶上的添加（T1001）：输入邮箱，Covey 以你的身份在通讯录里查到正好这一个人就加进来；写错了在框下面说 */
const ContactAdd: React.FC<{ ops: Ops }> = ({ ops }) => {
  const [text, setText] = useState<string>('');
  const [bad, setBad] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['proxy:add'];
  const busy: boolean = s?.phase === 'saving';
  const add = (): void => {
    const email: string = text.trim();
    if (!EMAIL_RE.test(email)) {
      setBad(true);
      return;
    }
    setBad(false);
    void ops.run('proxy:add', { what: 'proxy', op: 'add', email });
    setText('');
  };
  return (
    <div className="st-addc">
      <div className="st-addr">
        <input className="st-in-t" type="email" value={text} maxLength={200} disabled={busy} placeholder="输入邮箱添加，如 name@example.com" aria-label="按邮箱添加到白名单"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => { setText(e.target.value); setBad(false); }}
          onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') add(); }} />
        <button type="button" className="btn pri" disabled={busy || !text.trim()} onClick={add}>添加</button>
      </div>
      {bad ? <p className="st-bad">邮箱格式不对</p> : null}
      <Receipt s={s} />
    </div>
  );
};

/** 二维码还剩多久：“2:41 后失效” */
const leftWords = (until: number, now: number): string => {
  const left: number = Math.max(0, Math.round(until - now));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')} 后失效`;
};

/** 登录一行右边（T1001）：发送器支持时就在这里扫码登录（没登录写“扫码登录”，登录了写“重新登录”），二维码出在这一行下面；
 * 不支持时没登录才给“去飞书扫码” */
const LoginAction: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string; login: 'ok' | 'out' | 'unknown' }> = ({ p, ops, feishu, login }) => {
  const s: Phase | undefined = ops.st['proxy:login'];
  const busy: boolean = s?.phase === 'saving' || p.qr?.state === 'starting' || p.qr?.state === 'waiting';
  if (!p.login_web) return login === 'ok' ? null : <FeishuLink feishu={feishu} text="去飞书扫码" />;
  return (
    <button type="button" className={login === 'ok' ? 'btn sm' : 'btn pri sm'} disabled={busy}
      onClick={() => void ops.run('proxy:login', { what: 'proxy', op: 'login' })}>{login === 'ok' ? '重新登录' : '扫码登录'}</button>
  );
};

/** 二维码（T1001）：网页发起的扫码登录在等扫码时，登录一行下面一块：二维码、用飞书手机端扫、还剩多久；没成写原因 */
const LoginQr: React.FC<{ qr: NonNullable<SettingsProxyPage['qr']> }> = ({ qr }) => {
  const now: number = useTick(1000);
  if (qr.state === 'starting') return <div className="st-qr"><span className="st-faint">正在生成二维码…</span></div>;
  if (qr.state === 'failed') return <div className="st-qr"><span className="st-bad">登录失败：{qr.words || '未获取到结果'}</span></div>;
  if (qr.state !== 'waiting' || !qr.image) return null;
  return (
    <div className="st-qr">
      <img src={qr.image} alt="代答登录二维码" width={132} height={132} />
      <div>
        <b>用飞书手机端扫码</b>
        <p className="st-faint">{qr.until ? leftWords(qr.until, now) : ''}{qr.until ? ' · ' : ''}扫码后自动更新状态</p>
      </div>
    </div>
  );
};

/** 代答（T1001）：一张卡两行——代答（状况 + 开关）、登录（开着时才有，能就地扫码）；白名单一张卡，顶上按邮箱添加。模型挪到了「模型」页 */
const ProxyTab: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const probs: string[] = p.problems ?? [];
  const login: 'ok' | 'out' | 'unknown' = loginOf(p);
  return (
    <>
      <div className="st-list st-card">
        <Item label="代答" desc={proxyLine(p)}><ProxyToggle enabled={p.enabled} ops={ops} /></Item>
        {p.enabled ? (
          <Item label="登录" tone={login === 'out' ? 'warn' : undefined}
            desc={login === 'ok' ? <><i className="st-dot ok" aria-hidden="true" />已登录</> : login === 'out' ? '未登录，回复无法发出' : '未检查'}>
            <LoginAction p={p} ops={ops} feishu={feishu} login={login} />
          </Item>
        ) : null}
        {p.enabled && p.qr ? <LoginQr qr={p.qr} /> : null}
      </div>
      <Receipt s={s} />
      <Receipt s={ops.st['proxy:login']} />
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}
      <h3 className="st-h">白名单</h3>
      <div className="st-list st-card">
        <ContactAdd ops={ops} />
        {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">暂无白名单成员</span></div>}
      </div>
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
          <Item label={g.title}>
            <ModelPicker title={`${g.title}的模型`} rows={model} layout={layout} ops={ops} eff={eff} mk={g.look === 'proxy' ? proxyMk : undefined} />
          </Item>
        ) : null}
        {rows.filter((r: SettingsRow) => !isModelRow(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
      </div>
    );
  } else if (g.look === 'line') {
    body = <div className="st-list st-card">{rows.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} hint={moreNote} />)}</div>;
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
  } else if (g.look === 'links') {
    body = (
      <div className="st-list st-card">
        {g.items.flatMap((it: SearchItem) => (it.kind === 'link' ? [
          <Item key={it.key} label={it.label} desc={it.value}><Link className="st-link" to={it.to} data-testid="settings-workspace-hit">去工作空间</Link></Item>,
        ] : []))}
      </div>
    );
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
        <p className="st-faint">可按名称、当前值或生效时机搜索</p>
      </div>
    );
  }
  return (
    <>
      <p className="st-found">找到 {n} 项，修改即自动保存</p>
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

/** 自托管构建才有的“已登录的浏览器”。__SELFHOST__ 是构建期常量（vite.selfhost.config.ts 里是 true，vite.config.ts 里是 false）：
 *  妙搭构建里这一段连同 import 整个摇掉，不多出一个永远不加载的分块，一键部署也不用带上自托管的文件 */
const SessionsPanel = __SELFHOST__ ? lazy(() => import('@client/src/selfhost/SessionsPanel')) : null;

const Body: React.FC<{ data: SettingsData; tab: string; ops: Ops }> = ({ data, tab, ops }) => {
  const page = (data as unknown as Record<string, unknown>)[tab];
  const f: string = data.feishu;
  if (isErr(page)) return <ErrorPage error={page.error} />;
  if (!page) return <ErrorPage error="暂无此页配置数据" />;
  switch (tab) {
    case 'config': return <ConfigTab p={page as SettingsConfigPage} proxy={isProxyPage(data.proxy) ? data.proxy : undefined} ops={ops} />;
    case 'topic': return <TopicTab p={page as SettingsTopicPage} ops={ops} />;
    case 'main': return <MainTab p={page as SettingsMainPage} ops={ops} />;
    case 'workspace': return <WorkspaceTab p={page as SettingsWorkspacePage} ops={ops} />;
    case 'groups': return <GroupsTab p={page as SettingsGroupsPage} ops={ops} />;
    case 'proxy': return <ProxyTab p={page as SettingsProxyPage} ops={ops} feishu={f} />;
    default: return <ErrorPage error="暂不支持显示此页面" />;
  }
};

/* 设置目录（B1，DESIGN 2.1）：模型 · 工作空间 · 记忆 · 代答 · 用量 · 账号与额度 · 更新。
   「工作空间」（WORKSPACE_TAB，/settings/workspace）：Covey 推了常用路径、设备或主目录块就有，右边嵌 WorkspacePane（Workspace.tsx：常用路径建议、
   AGENTS.md 建议和原来的路径与设备）；旧 Covey 没推 repos 时推的「工作区」页（key 也是 workspace）照旧由 Body 画 WorkspaceTab。
   「记忆」（MEMORY_TAB，/settings/memory）：记忆开着（v43 一页式，旧 Covey v37 照旧画 MainMemory）才有，数据不在 settings 条目里，自己取，
   右边嵌 MemoryPane。两项各挂自己的待审核数（pathsDevices.ts memoryPending、workspacePending）。 */
/** 「用量」（T1001：从看板右栏的用量卡挪进设置，排在代答后、账号与额度前）：数据不在 settings 条目里，自己取；/usage 跳过来 */
const USAGE_TAB = { key: 'usage', label: '用量' };

const SettingsPage: React.FC = () => {
  const { tab, sub } = useParams<{ tab: string; sub?: string }>();
  const loc = useLocation();
  const q = useSettings();
  const mem = useMemoryMode();
  const ops: Ops = useOps();
  const snap = q.data ?? null;
  const [query, setQuery] = useState<string>('');
  // 「记忆」一类：记忆开着（v43、旧 Covey 的 v37）；「工作空间」：推了常用路径、设备或主目录块。各自的待审核数（迁移带来的不算）挂在那一行右边
  const memoryOn: boolean = mem.mode === 'v43' || mem.mode === 'v37';
  const pending: number = mem.mode === 'v43' ? memoryPending(mem.index?.counts) : 0;
  const wsPending: number = mem.mode === 'v43' ? workspacePending(mem.index?.counts) : 0;
  // 「更新」（v39）：Covey 认 upgrade 操作、也推过版本条目才有，排在最后
  const upgradable: boolean = canDo(snap?.data.ops, 'upgrade');
  const up = useUpgrade(upgradable);
  const upgradeShown: boolean = upgradeOn(snap?.data.ops, up.data);
  // v43：Covey 推了 repos 就把「工作区」换成「仓库」（旧 Covey 照旧）；「常用路径」「设备」两页的内容在「工作空间」里，这里不画
  const covTabs: { key: string; label: string }[] = snap ? settingsTabsLeft(RP.tabsWithRepos(snap.data.tabs, snap.data)) : [];
  const oldWorkspace: boolean = covTabs.some((t) => t.key === WORKSPACE_TAB.key);
  const base: { key: string; label: string }[] = snap ? settingsTabs(covTabs, { workspace: workspaceOn(snap.data), memory: memoryOn }) : [];
  // 「账号与额度」（v42）：Covey 认 quota_refresh 操作、也推了来源才有，排在「更新」前
  const quotable: boolean = canDo(snap?.data.ops, 'quota_refresh');
  const qt = useQuota(quotable);
  const quotaShown: boolean = quotaOn(snap?.data.ops, qt.data);
  const withUsage: { key: string; label: string }[] = snap ? [...base, USAGE_TAB] : base;
  const withQuota: { key: string; label: string }[] = quotaShown ? [...withUsage, QUOTA_TAB] : withUsage;
  const tabs: { key: string; label: string }[] = upgradeShown ? [...withQuota, UPGRADE_TAB] : withQuota;
  const qMark: boolean = quotaShown && !!capsuleOf(qt.data?.data);
  const mark: boolean = !!upgradeMark(up.data?.data);
  const first: string | undefined = tabs[0]?.key;
  const desktop: boolean = useIsDesktop();
  // 周期任务（v48）：手机没有侧栏，从设置首页进（T1022）
  const schedOn: boolean = schedulesOn(snap?.data.ops, useSchedules(canDo(snap?.data.ops, 'schedule_save')).data);
  const searchable: SearchGroup[] = useMemo(() => (snap ? searchGroups(snap.data, tabs) : []), [snap, tabs]);
  // 手机的分类页没有搜索框：首页的搜索词不带进去
  const searching: boolean = query.trim().length > 0 && (desktop || !tab);
  const found: SearchGroup[] = useMemo(() => filterGroups(searchable, query), [searchable, query]);
  const counts: Record<string, number> = countByTab(found);
  const moreNote: string = snap && snap.data.config && !('error' in snap.data.config) ? snap.data.config.more_note : '';
  // 「记忆」「更新」要等各自的数据取回来再判断有没有，免得刷新时先被跳到第一页
  // 旧地址 /settings/repos、/settings/nodes、/settings/devices 和 /settings/memory/paths（repos、devices、nodes）跳到「工作空间」，参数全带上（DESIGN 2.2）
  const moved: string | null = movedTo(tab, sub);
  if (moved) return <Navigate to={withSearch(moved, loc.search)} replace />;
  // /settings/<别的>/<子路径>：只有「记忆」有下一级（paths 和旧页签），别的去掉子路径
  if (sub && tab !== MEMORY_TAB.key) return <Navigate to={withSearch(`/settings/${tab}`, loc.search)} replace />;
  const waiting: boolean = (tab === MEMORY_TAB.key && mem.mode === 'loading') || (tab === UPGRADE_TAB.key && upgradable && up.isLoading) || (tab === QUOTA_TAB.key && quotable && (qt.isLoading || (qt.isError && !qt.data)));
  // 手机（T1022）：/settings 是设置首页（一类一行的列表），不跳到第一类
  if (snap && first && !waiting && (desktop ? !tab || !tabs.some((t) => t.key === tab) : !!tab && !tabs.some((t) => t.key === tab))) {
    return <Navigate to={desktop ? `/settings/${first}` : '/settings'} replace />;
  }
  if (!desktop && !tab) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="设置" />
        <div className="st-wrap">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <SettingsHome
              tabs={tabs}
              marks={{ pending, workspace: oldWorkspace ? 0 : wsPending, upgrade: mark, quota: qMark }}
              schedules={schedOn}
              search={<SearchBox q={query} onChange={setQuery} />}
              results={searching ? <div className="st-body"><SearchResults found={found} q={query} ops={ops} moreNote={moreNote} /></div> : null}
            />
          ) : (
            <div className="st-empty">
              <p>尚未同步设置数据，请确认服务已升级并运行</p>
            </div>
          )}
        </div>
      </div>
    );
  }
  // 手机的分类页：页头写这一类、带返回键回设置首页；没有左边那列分类，内容里不再重复一个大标题（st-ph 在 mobile.css 里收起）
  const label: string = tabs.find((t) => t.key === tab)?.label ?? '设置';
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {desktop ? <Head title="设置" /> : <Head title={label} back="/settings" />}
      <div className="st-wrap">
        {/* T970 A 版：左侧分类（搜索框在上面）+ 右侧内容，各页同一个宽度 */}
        <div className="st-in st-a">
          {q.isLoading ? <p className="st-faint">读取中…</p> : snap ? (
            <>
              {desktop ? (
              <aside className="st-side">
                <SearchBox q={query} onChange={setQuery} />
                <nav className="st-nav" aria-label="设置分类">
                  {tabs.map((t) => (
                    <NavLink key={t.key} to={`/settings/${t.key}`} onClick={() => setQuery('')}
                      className={({ isActive }) => ['st-nv', isActive && !searching ? 'on' : '', searching && !counts[t.key] ? 'dim' : ''].filter(Boolean).join(' ')}>
                      <span className="st-nv-t">{t.label}</span>
                      {searching && counts[t.key] ? <span className="st-tabn">{counts[t.key]}</span> : null}
                      {t.key === WORKSPACE_TAB.key && !oldWorkspace && wsPending && !searching ? <em className="a-badge wait" title={`有 ${wsPending} 条常用路径或 AGENTS.md 建议待处理`} data-testid="settings-workspace-pending">{wsPending}</em> : null}
                      {t.key === MEMORY_TAB.key && pending && !searching ? <em className="a-badge wait" title={`有 ${pending} 条记忆待审核`} data-testid="settings-memory-pending">{pending}</em> : null}
                      {t.key === UPGRADE_TAB.key && mark ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                      {t.key === QUOTA_TAB.key && qMark ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                    </NavLink>
                  ))}
                </nav>
              </aside>
              ) : null}
              <div className="st-body">
                {searching ? <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} />
                  : tab === WORKSPACE_TAB.key && !oldWorkspace ? (
                    <>
                      <h2 className="st-ph">{WORKSPACE_TAB.label}</h2>
                      <WorkspacePane />
                    </>
                  ) : tab === MEMORY_TAB.key ? (
                    <>
                      <h2 className="st-ph">{MEMORY_TAB.label}</h2>
                      {mem.mode === 'v37' ? <MainMemory /> : <MemoryPane sub={sub} />}
                    </>
                  ) : tab === USAGE_TAB.key ? (
                    <>
                      <h2 className="st-ph">{USAGE_TAB.label}</h2>
                      <UsagePanel />
                    </>
                  ) : tab === UPGRADE_TAB.key ? <UpgradePanel /> : tab === QUOTA_TAB.key ? <QuotaPanel /> : (
                    <>
                      <h2 className="st-ph">{tabs.find((t) => t.key === tab)?.label ?? ''}</h2>
                      <Body data={snap.data} tab={tab ?? ''} ops={ops} />
                    </>
                  )}
                {SessionsPanel && tab === 'config' && !searching ? <Suspense fallback={null}><SessionsPanel /></Suspense> : null}
              </div>
            </>
          ) : (
            <div className="st-empty">
              <p>尚未同步设置数据，请确认服务已升级并运行</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
export default SettingsPage;
