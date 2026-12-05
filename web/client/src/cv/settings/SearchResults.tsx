/** 设置页的搜索框和搜索结果（从 Settings.tsx 搬出来，T1171）。 */
import React, { useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import { Search, X } from 'lucide-react';
import type { SettingsRow } from '@shared/api.interface';
import { Receipt, type Ops } from '../settingsOps';
import { sameWhen, whenLine, type SearchGroup, type SearchItem } from '../settingsSearch';
import { TOPIC_LAYOUT, MAIN_LAYOUT, LEAD_LAYOUT, PROXY_LAYOUT, ASSIST_LAYOUT, Eff, Item, LineView, TimeRow, isModelRow } from './parts';
import { ModelPicker } from './ModelPicker';
import { ContactRow, proxyMk, ProxyToggle } from './ProxyTab';
import { GroupRow } from './LegacyTabs';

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
    const rowHint: string = g.id === 'config:more' ? moreNote : g.note;
    const mk = g.tab === 'proxy' ? proxyMk : undefined;
    body = <div className="st-list st-card">{rows.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} hint={rowHint} mk={mk} />)}</div>;
  } else if (g.look === 'time') {
    body = <div className="st-list st-card">{rows.map((r: SettingsRow) => <TimeRow key={r.key} row={r} ops={ops} hint={g.note} />)}</div>;
  // compat(v21 的新话题页、管家页和已下线的群聊页，L4)：旧 Covey 推 topic、main、groups 页时照旧画；retire when 在用的 Covey 都报到 ≥ v22、且都是群聊页下线之后的版本（版本握手），再预告一个版本后删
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
          <Item key={it.key} label={it.label} desc={it.value}>
            {g.tab === 'workspace'
              ? <Link className="st-link" to={it.to} data-testid="settings-workspace-hit">{g.go ?? `去${g.tabLabel}`}</Link>
              : <Link className="st-link" to={it.to} data-testid={`settings-${g.tab}-hit`}>{g.go ?? `去${g.tabLabel}`}</Link>}
          </Item>,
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

export const SearchResults: React.FC<{ found: SearchGroup[]; q: string; ops: Ops; moreNote: string }> = ({ found, q, ops, moreNote }) => {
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
export const SearchBox: React.FC<{ q: string; onChange: (v: string) => void }> = ({ q, onChange }) => {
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
