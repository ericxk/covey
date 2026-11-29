import React, { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Plus } from 'lucide-react';
import type { SettingsDeviceRow, SettingsNodesPage, SettingsRepoItem, SettingsReposPage } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { Confirm, Note, Receipt, useOps, type Ops, type Phase } from './settingsOps';
import { ago } from './topicText';
import { useTick } from './ui';
import * as RP from './reposPage';
import * as DV from './devicesPage';
import * as PD from './pathsDevices';
import * as DM from './deviceMonitor';
import { DeviceMonitor } from './DeviceMonitor';
import './settings.css';
import './repos.css';
import './pathsdevices.css';

/* 「记忆」的「路径与设备」一段（/settings/memory/paths，T985；记忆整体在设置左侧目录里）：设置页原来的「常用路径」「设备」两页并成一页，从上到下是主目录一行、
   常用设备（没开多设备或没有远端机器时收成一行「＋ 添加远端设备」；装了监控节点的每台下面是 CPU、内存、磁盘三张监控图，v50，DeviceMonitor.tsx）、常用路径。数据还是设置条目里的 repos、nodes，操作还是
   设置的 repos_*、device_*、node_* 几种，读写 repos.json、devices.json 的护栏都在 Covey 那头，这里一个没少。
   纯函数在 pathsDevices.ts、reposPage.ts、devicesPage.ts，样式 pathsdevices.css（pd-）、repos.css（rp-、dv-）。 */

/* ---------- 常用路径：一条一行 ---------- */
const RepoRow: React.FC<{ it: SettingsRepoItem; page: SettingsReposPage; ops: Ops; now: number; hit: boolean }> = ({ it, page, ops, now, hit }) => {
  const [edit, setEdit] = useState<boolean>(false);
  const [ask, setAsk] = useState<boolean>(false);
  const [d, setD] = useState<RP.RepoDraft>(RP.draftOf(it));
  const sid = `repo:set:${it.name}`;
  const rid = `repo:rm:${it.name}`;
  const busy: boolean = ops.st[sid]?.phase === 'saving';
  const payload = RP.repoSetPayload(it, d);
  const save = (): void => {
    if (!payload) return;
    setEdit(false);
    void ops.run(sid, payload);
  };
  return (
    <div className={`rp-row${it.status !== 'active' ? ' dim' : ''}${hit ? ' pd-hit' : ''}`} id={`pd-path-${it.name}`} data-testid="path-row">
      <div className="rp-main">
        <div className="rp-hd">
          <b className="rp-name">{it.name}</b>
          {PD.rowTags(it, page).map((t) => <span key={t.text} className={`pill tone-${t.tone}`}>{t.text}</span>)}
        </div>
        {it.note ? <div className="rp-note">{it.note}</div> : null}
        <div className="rp-meta">{RP.repoMeta(it, now, ago).join(' · ')}</div>
      </div>
      {!edit && !ask ? (
        <div className="rp-act">
          <button type="button" className="st-link" disabled={busy} onClick={() => { setD(RP.draftOf(it)); setEdit(true); }}>改</button>
          <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button>
        </div>
      ) : null}
      {edit ? (
        <div className="rp-edit">
          <div className="rp-f">
            <input
              className="st-in-t"
              value={d.note}
              maxLength={RP.NOTE_MAX}
              autoFocus
              placeholder="写一句它是干什么的"
              aria-label="用途"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })}
              onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEdit(false); }}
            />
            <span className="st-cnt">{Array.from(d.note).length}/{RP.NOTE_MAX}</span>
          </div>
          <div className="rp-f">
            <select className="st-sel" aria-label="状态" value={d.status} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setD({ ...d, status: e.target.value as RP.RepoStatus })}>
              {RP.STATUS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
            </select>
            <select className="st-sel" aria-label="写法" value={d.write_mode} disabled={RP.fixedInPlace(it)} title={RP.fixedInPlace(it) ? '目录和设备上的路径只能原地改' : undefined}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setD({ ...d, write_mode: e.target.value as RP.RepoWriteMode })}>
              {RP.MODE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
            </select>
          </div>
          <div className="rp-f">
            <button type="button" className="btn pri sm" disabled={!payload} onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
          </div>
        </div>
      ) : null}
      {ask ? (
        <Confirm
          text="只是不再登记，目录不删"
          ok="确认移除"
          busy={ops.st[rid]?.phase === 'saving'}
          onOk={() => { setAsk(false); void ops.run(rid, RP.repoRemovePayload(it.name)); }}
          onNo={() => setAsk(false)}
        />
      ) : null}
      <Receipt s={ops.st[sid]} />
      <Receipt s={ops.st[rid]} />
    </div>
  );
};

/** 加一条常用路径：列表最后一行，点「＋ 添加常用路径」才展开（不另起一块框） */
const RepoAdd: React.FC<{ ops: Ops; devices?: RP.PathDevice[]; onClose: () => void }> = ({ ops, devices, onClose }) => {
  const [path, setPath] = useState<string>('');
  const [name, setName] = useState<string>('');
  const [note, setNote] = useState<string>('');
  const [device, setDevice] = useState<string>('');
  const [more, setMore] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['repo:add'];
  const busy: boolean = s?.phase === 'saving';
  const list: RP.PathDevice[] = devices ?? [];
  const where: string = list.some((d) => d.alias === device) ? device : '';
  const payload = RP.repoAddPayload(path, name, note, where);
  const add = (): void => {
    if (!payload) return;
    void ops.run('repo:add', payload);
    setPath(''); setName(''); setNote('');
  };
  const onKey = (e: React.KeyboardEvent): void => { if (e.key === 'Enter') add(); if (e.key === 'Escape') onClose(); };
  return (
    <div className="rp-add pd-form" data-testid="path-add">
      <div className="rp-addrow">
        {list.length ? (
          <select className="st-sel rp-where" aria-label="在哪台机器上" value={where} disabled={busy} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setDevice(e.target.value)}>
            <option value="">本机</option>
            {list.map((d: RP.PathDevice) => <option key={d.alias} value={d.alias}>{d.title || d.alias}</option>)}
          </select>
        ) : null}
        <input className="st-in-t" value={path} maxLength={RP.PATH_MAX} disabled={busy} autoFocus placeholder={RP.addHint(where, list)} aria-label="路径"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPath(e.target.value)} onKeyDown={onKey} />
        <button type="button" className="btn pri" disabled={busy || !payload} onClick={add}>添加</button>
      </div>
      {more ? (
        <div className="rp-addrow">
          <input className="st-in-t" value={name} maxLength={RP.NAME_MAX} disabled={busy} placeholder="名字（可不填）" aria-label="名字"
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setName(e.target.value)} onKeyDown={onKey} />
          <input className="st-in-t" value={note} maxLength={RP.NOTE_MAX} disabled={busy} placeholder="用途（可不填）" aria-label="用途"
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNote(e.target.value)} onKeyDown={onKey} />
        </div>
      ) : null}
      <div className="pd-form-ft">
        <span className="pd-hint">{list.length ? '有 .git 的记成仓库，没有的记成目录（只能原地改）。设备上的路径由那台设备查，最多等 5 秒。' : '有 .git 的记成仓库，没有的记成目录（只能原地改）。'}</span>
        {more ? null : <button type="button" className="st-link" onClick={() => setMore(true)}>名字和用途</button>}
        <button type="button" className="st-link" onClick={onClose}>收起</button>
      </div>
      <Receipt s={s} />
    </div>
  );
};

/** 可清理的 worktree：有才列，勾选后先确认再发；没有时一行灰字 */
const RepoPrune: React.FC<{ p: SettingsReposPage; ops: Ops }> = ({ p, ops }) => {
  const list = p.worktrees?.prunable ?? [];
  const [sel, setSel] = useState<string[]>([]);
  const [ask, setAsk] = useState<boolean>(false);
  const s: Phase | undefined = ops.st['wt:prune'];
  const busy: boolean = s?.phase === 'saving';
  // 快照变了，没了的勾选自动丢掉
  const picked: string[] = RP.keepSelected(sel, list);
  const batch = RP.pruneBatch(picked, list);
  if (!list.length) {
    return (
      <>
        <div className="rp-none">{RP.pruneEmptyText(p.worktrees?.total ?? 0)}</div>
        <Receipt s={s} />
      </>
    );
  }
  const all: boolean = picked.length === list.length;
  return (
    <section className="pd-sec" aria-label="可清理的 worktree">
      <div className="pd-h"><h3 className="pd-t">可清理的 worktree</h3><span className="pd-n">{list.length}</span></div>
      <div className="pd-list">
        <div className="rp-pr-hd">
          <label className="rp-chk"><input type="checkbox" checked={all} onChange={() => { setAsk(false); setSel(RP.toggleAll(picked, list)); }} />全选</label>
        </div>
        {list.map((w) => {
          const k: string = RP.pruneKey(w);
          return (
            <label key={k} className="rp-pr">
              <input type="checkbox" checked={picked.includes(k)} onChange={() => { setAsk(false); setSel(RP.toggleKey(picked, k)); }} />
              <span className="rp-prt">{RP.pruneLine(w)}</span>
            </label>
          );
        })}
        <div className="rp-pr-ft">
          {ask && picked.length ? (
            <Confirm
              text={RP.pruneAskText(batch.paths.length, batch.rest)}
              ok="确认清理"
              busy={busy}
              onOk={() => { setAsk(false); setSel(picked.filter((x) => !batch.paths.includes(x))); void ops.run('wt:prune', RP.prunePayload(batch.paths)); }}
              onNo={() => setAsk(false)}
            />
          ) : (
            <button type="button" className="btn" disabled={busy || !picked.length} onClick={() => setAsk(true)}>清理选中的 {picked.length} 个</button>
          )}
        </div>
      </div>
      <Receipt s={s} />
    </section>
  );
};

/** 一组小筛选（全部 / 本机 / 各台设备，或 全部 / 仓库 / 目录） */
const Filter: React.FC<{ label: string; value: string; options: { value: string; text: string }[]; onPick: (v: string) => void }> = ({ label, value, options, onPick }) => (
  <div className="st-opts rp-filter" role="radiogroup" aria-label={label}>
    {options.map((o) => (
      <button key={o.value || 'all'} type="button" role="radio" aria-checked={value === o.value} className={`st-opt sm${value === o.value ? ' on' : ''}`} onClick={() => onPick(o.value)}>{o.text}</button>
    ))}
  </div>
);

const PathsBlock: React.FC<{ p: SettingsReposPage; ops: Ops; focus: string }> = ({ p, ops, focus }) => {
  const now: number = useTick(60000);
  const [place, setPlace] = useState<string>('');
  const [kind, setKind] = useState<RP.KindFilter>('');
  const [adding, setAdding] = useState<boolean>(false);
  // 从搜索点进来指到一条：筛选清掉，免得它正好被筛掉
  useEffect(() => {
    if (focus) {
      setPlace('');
      setKind('');
    }
  }, [focus]);
  const places = RP.placeOptions(p);
  const kinds: boolean = RP.showKindFilter(p.items);
  const at: string = places.some((o) => o.value === place) ? place : '';
  const shown: SettingsRepoItem[] = RP.filterItems(p.items, at, kinds ? kind : '');
  return (
    <section className="pd-sec" id="pd-paths" aria-label="常用路径">
      <div className="pd-h">
        <h3 className="pd-t">常用路径</h3>
        <span className="pd-n">{p.items.length}</span>
        {places.length || kinds ? (
          <div className="rp-filters pd-filters">
            {places.length ? <Filter label="在哪" value={at} options={places} onPick={setPlace} /> : null}
            {kinds ? <Filter label="类型" value={kind} options={RP.KIND_FILTERS} onPick={(v: string) => setKind(v as RP.KindFilter)} /> : null}
          </div>
        ) : null}
      </div>
      <div className="pd-list rp-list">
        {shown.length ? shown.map((it) => <RepoRow key={it.name} it={it} page={p} ops={ops} now={now} hit={focus === it.name} />)
          : <div className="pd-empty">{p.items.length ? '没有符合筛选的' : '还没有常用路径：在对话里说“以后 X 项目在 /path”，或在下面加一条。'}</div>}
        {adding ? <RepoAdd ops={ops} devices={p.devices} onClose={() => setAdding(false)} /> : (
          <button type="button" className="pd-more" onClick={() => setAdding(true)} data-testid="path-add-open"><Plus aria-hidden="true" />添加常用路径</button>
        )}
      </div>
      <RepoPrune p={p} ops={ops} />
    </section>
  );
};

/* ---------- 常用设备：一台一行（devices.json 和监控节点按别名并成一行） ---------- */
const AccessSwitch: React.FC<{ r: SettingsDeviceRow; ops: Ops }> = ({ r, ops }) => {
  const id = `device:access:${r.alias}`;
  const s: Phase | undefined = ops.st[id];
  const [want, setWant] = useState<DV.Access | null>(null);
  useEffect(() => setWant(null), [r.access]);
  const cur: string = want !== null && s?.phase !== 'failed' ? want : r.access;
  return (
    <div className="st-opts dv-access" role="radiogroup" aria-label={`${r.title} 可写还是只读`}>
      {(['read', 'write'] as DV.Access[]).map((a: DV.Access) => (
        <button key={a} type="button" role="radio" aria-checked={cur === a} disabled={s?.phase === 'saving'} className={`st-opt sm${cur === a ? ' on' : ''}`}
          onClick={() => { if (cur === a) return; setWant(a); void ops.run(id, DV.accessPayload(r, a)); }}>{DV.accessText(a)}</button>
      ))}
    </div>
  );
};

const DeviceRow: React.FC<{ r: SettingsDeviceRow; ops: Ops; now: number; canNode: boolean; hit: boolean; range: DM.Range }> = ({ r, ops, now, canNode, hit, range }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const [edit, setEdit] = useState<boolean>(false);
  const [d, setD] = useState<DV.EditDraft>(DV.editDraftOf(r));
  const cid = `device:check:${r.alias}`;
  const sid = `device:set:${r.alias}`;
  const rid = `device:rm:${r.alias}`;
  const nid = `device:node:${r.alias}`;
  const check = DV.checkLine(r, now, ago);
  // 紧凑：连接、监控、体检并成一行灰字；体检没过另起一行红字。监控的数字画成图时（v50）灰字里不再写一遍
  const charted: boolean = DM.showMonitor(r);
  const meta: string = [DV.linkLine(r), DV.nodeLine(r, charted), check.bad ? '' : check.text].filter(Boolean).join(' · ');
  const payload = DV.deviceSetPayload(r, d);
  const removable: boolean = !r.local && (r.listed || !!r.node);
  const save = (): void => {
    if (!payload) return;
    setEdit(false);
    void ops.run(sid, payload);
  };
  return (
    <div className={`rp-row dv-row${hit ? ' pd-hit' : ''}`} id={`pd-device-${r.alias}`} data-testid="device-row">
      <div className="rp-main">
        <div className="rp-hd">
          <i className={`st-dot ${DV.busy(r) ? 'busy' : DV.rowDot(r)}`} aria-hidden="true" />
          <b className="rp-name">{r.title}</b>
          {r.title !== r.alias && !r.local ? <span className="st-faint dv-alias">{r.alias}</span> : null}
          {DV.rowTags(r).map((t: string) => <span key={t} className={`pill ${t === '可写' ? 'tone-result' : 'tone-queued'}`}>{t}</span>)}
          {r.note ? <span className="rp-note pd-note">{r.note}</span> : null}
        </div>
        {meta ? <div className="rp-meta">{meta}</div> : null}
        {check.bad ? <div className="rp-meta dv-bad">{check.text}</div> : null}
      </div>
      {!edit && !ask ? (
        <div className="rp-act">
          {r.listed ? <AccessSwitch r={r} ops={ops} /> : null}
          {r.listed && r.runs ? <button type="button" className="st-link" disabled={DV.busy(r) || ops.st[cid]?.phase === 'saving'} onClick={() => void ops.run(cid, { what: 'device_check', alias: r.alias })}>体检</button> : null}
          {DV.canInstallNode(r, canNode) ? <button type="button" className="st-link" disabled={ops.st[nid]?.phase === 'saving'} onClick={() => void ops.run(nid, DV.nodeAddPayload(r))}>装监控节点</button> : null}
          {r.listed ? <button type="button" className="st-link" onClick={() => { setD(DV.editDraftOf(r)); setEdit(true); }}>改</button> : null}
          {removable ? <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button> : null}
        </div>
      ) : null}
      {edit ? (
        <div className="rp-edit">
          <div className="rp-f">
            <input className="st-in-t" value={d.title} maxLength={DV.TITLE_MAX} placeholder="名字" aria-label="名字" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, title: e.target.value })} />
            <input className="st-in-t" value={d.note} maxLength={DV.NOTE_MAX} placeholder="用途（一行）" aria-label="用途" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })} />
          </div>
          {r.runs ? (
            <div className="rp-f">
              <input className="st-in-t" value={d.ssh} maxLength={DV.SSH_MAX} placeholder="ssh 地址，如 me@host -p 22" aria-label="ssh 地址" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, ssh: e.target.value })} />
            </div>
          ) : null}
          <div className="rp-f">
            <button type="button" className="btn pri sm" disabled={!payload} onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => setEdit(false)}>取消</button>
          </div>
        </div>
      ) : null}
      {ask ? (
        <Confirm text={DV.removeAsk(r)} ok="确认移除" busy={ops.st[rid]?.phase === 'saving'} onOk={() => { setAsk(false); void ops.run(rid, { what: 'device_remove', alias: r.alias }); }} onNo={() => setAsk(false)} />
      ) : null}
      {charted ? <DeviceMonitor r={r} range={range} now={now} /> : null}
      {r.checking?.state === 'done' && r.checking.message ? <div className="st-rc">{r.checking.message}</div> : null}
      <Receipt s={ops.st[cid]} />
      <Receipt s={ops.st[sid]} />
      <Receipt s={ops.st[rid]} />
      <Receipt s={ops.st[nid]} />
      <Receipt s={ops.st[`device:access:${r.alias}`]} />
    </div>
  );
};

/** 旧 Covey（v45 及以前）的设备页只有监控节点：一台一行 */
const NodeRow: React.FC<{ n: SettingsNodesPage['items'][number]; ops: Ops }> = ({ n, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `node:${n.alias}`;
  const s: Phase | undefined = ops.st[id];
  return (
    <div className="rp-row dv-row">
      <div className="rp-main">
        <div className="rp-hd">
          <i className={`st-dot ${n.dot ?? (n.grey ? 'never' : 'ok')}`} aria-hidden="true" />
          <b className="rp-name">{n.title}</b>
        </div>
        <div className="rp-meta">{n.line}</div>
      </div>
      {!n.local && !ask ? <div className="rp-act"><button type="button" className="st-link danger" disabled={s?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button></div> : null}
      {ask ? (
        <Confirm text={`移除设备 ${n.title}？`} ok="确认移除" busy={s?.phase === 'saving'} onOk={() => { setAsk(false); void ops.run(id, { what: 'node_remove', alias: n.alias }); }} onNo={() => setAsk(false)} />
      ) : null}
      <Receipt s={s} />
    </div>
  );
};

/** 加一台设备（v46：devices.json，填了 ssh 先体检、默认只读；旧 Covey：经 ssh 装监控节点）：列表最后一行展开，不另起一块框 */
const DeviceAdd: React.FC<{ p: SettingsNodesPage | null; ops: Ops; onClose: () => void }> = ({ p, ops, onClose }) => {
  const v46: boolean = !p || DV.hasRows(p);
  const [d, setD] = useState<DV.DeviceDraft>(DV.emptyDraft());
  const id: string = v46 ? 'device:add' : 'node:add';
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  const bad: boolean = !!d.name && !DV.NAME.test(d.name);
  const payload: Record<string, unknown> | null = v46
    ? DV.deviceAddPayload(d)
    : DV.NAME.test(d.name) && d.ssh.trim() ? { what: 'node_add', name: d.name, title: d.title.trim(), ssh: d.ssh.trim() } : null;
  const send = (): void => {
    if (!payload || busy) return;
    void ops.run(id, payload);
    setD(DV.emptyDraft());
  };
  return (
    <div className="st-form pd-form" data-testid="device-add">
      <label className="st-fl">名字<input className="st-in-t" value={d.name} maxLength={24} disabled={busy} autoFocus placeholder="小写字母开头，如 buildbox" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, name: e.target.value.trim() })} /></label>
      <label className="st-fl">显示名<input className="st-in-t" value={d.title} maxLength={DV.TITLE_MAX} disabled={busy} placeholder="可不填" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, title: e.target.value })} /></label>
      <label className="st-fl">ssh 地址<input className="st-in-t" value={d.ssh} maxLength={DV.SSH_MAX} disabled={busy} placeholder={v46 ? '~/.ssh/config 的别名或 user@host -p 22；可不填' : 'user@host -p 22'} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, ssh: e.target.value })} /></label>
      {v46 ? (
        <>
          <label className="st-fl">用途<input className="st-in-t" value={d.note} maxLength={DV.NOTE_MAX} disabled={busy} placeholder="一行，可不填" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setD({ ...d, note: e.target.value })} /></label>
          <div className="st-fl dv-fl">读写
            <div className="st-opts dv-access" role="radiogroup" aria-label="新设备可写还是只读">
              {(['read', 'write'] as DV.Access[]).map((a: DV.Access) => (
                <button key={a} type="button" role="radio" aria-checked={d.access === a} disabled={busy} className={`st-opt sm${d.access === a ? ' on' : ''}`} onClick={() => setD({ ...d, access: a })}>{DV.accessText(a)}</button>
              ))}
            </div>
          </div>
        </>
      ) : null}
      <div className="pd-form-ft">
        <span className={`pd-hint${bad ? ' bad' : ''}`}>
          {bad ? '名字只用小写字母、数字和 -，小写字母开头，最多 24 个'
            : !v46 ? '经 ssh 装监控节点'
              : d.ssh.trim() ? '先体检（ssh、设备端小程序、hello），过了才加进名单；新加的默认只读' : '不填 ssh：只能看状况，不能执行'}
        </span>
        <button type="button" className="st-link" onClick={onClose}>收起</button>
        <button type="button" className="btn pri" disabled={!payload || busy} onClick={send}>{v46 ? DV.addLabel(d) : '添加'}</button>
      </div>
      <Receipt s={s} />
    </div>
  );
};

const Pending: React.FC<{ p: SettingsNodesPage }> = ({ p }) => (
  <>
    {(p.adding ?? []).filter((j) => j.state !== 'done').map((j) => (
      <div key={`add-${j.alias}`} className="rp-row dv-row">
        <div className="rp-main"><div className="rp-hd">
          <i className={`st-dot ${j.state === 'checking' ? 'busy' : 'down'}`} aria-hidden="true" />
          <b className="rp-name">{j.alias}</b>
          <span className={`rp-meta${j.state === 'failed' ? ' dv-bad' : ''}`}>{j.state === 'checking' ? '体检中…' : `没加上：${j.message}`}</span>
        </div></div>
      </div>
    ))}
    {(p.joins ?? []).filter((j) => j.state !== 'done').map((j) => (
      <div key={`join-${j.alias}`} className="rp-row dv-row">
        <div className="rp-main"><div className="rp-hd">
          <i className={`st-dot ${j.state === 'joining' ? 'busy' : 'down'}`} aria-hidden="true" />
          <b className="rp-name">{j.alias}</b>
          <span className={`rp-meta${j.state === 'failed' ? ' dv-bad' : ''}`}>{j.state === 'joining' ? '监控节点安装中…' : `监控节点没装上：${j.message}`}</span>
        </div></div>
      </div>
    ))}
  </>
);

/** 监控图看近 1 小时还是近 24 小时：记在这台浏览器上 */
function useRange(): [DM.Range, (r: DM.Range) => void] {
  const [range, set] = useState<DM.Range>(() => {
    try {
      const kept: string | null = window.localStorage.getItem(DM.RANGE_KEY);
      return DM.isRange(kept) ? kept : 'h1';
    } catch {
      return 'h1';
    }
  });
  const pick = (r: DM.Range): void => {
    set(r);
    try { window.localStorage.setItem(DM.RANGE_KEY, r); } catch { /* 存不下就只管这一次 */ }
  };
  return [range, pick];
}

const RangeSwitch: React.FC<{ range: DM.Range; onPick: (r: DM.Range) => void }> = ({ range, onPick }) => (
  <div className="st-opts dv-access pd-end pd-range" role="radiogroup" aria-label="监控图的时间范围">
    {DM.RANGES.map((x) => (
      <button key={x.key} type="button" role="radio" aria-checked={range === x.key} className={`st-opt sm${range === x.key ? ' on' : ''}`}
        onClick={() => onPick(x.key)}>{x.label}</button>
    ))}
  </div>
);

const DevicesBlock: React.FC<{ p: SettingsNodesPage | null; err: string; ops: Ops; focus: string }> = ({ p, err, ops, focus }) => {
  const now: number = useTick(30000);
  const [adding, setAdding] = useState<boolean>(false);
  const [range, setRange] = useRange();
  const rs: Phase | undefined = ops.st['node:refresh'];
  const can: boolean = PD.canAddDevice(p);
  const addLine = adding ? (can ? <DeviceAdd p={p} ops={ops} onClose={() => setAdding(false)} /> : (
    <div className="pd-form pd-form-ft">
      <span className="pd-hint">{PD.NO_DEVICES}</span>
      <button type="button" className="st-link" onClick={() => setAdding(false)}>收起</button>
    </div>
  )) : (
    <button type="button" className="pd-more" onClick={() => setAdding(true)} data-testid="device-add-open"><Plus aria-hidden="true" />添加远端设备</button>
  );
  // 没开多设备、或一台远端机器都没有：整块就是一行「＋ 添加远端设备」，不画空的「常用设备」
  if (!err && PD.devicesFolded(p)) {
    return <section className="pd-sec pd-folded" id="pd-devices" aria-label="常用设备"><div className="pd-list">{addLine}</div></section>;
  }
  const rows: SettingsDeviceRow[] = p?.rows ?? [];
  const count: number = p ? (DV.hasRows(p) ? PD.remoteRows(p).length : p.items.filter((n) => !n.local).length) : 0;
  return (
    <section className="pd-sec" id="pd-devices" aria-label="常用设备">
      <div className="pd-h">
        <h3 className="pd-t">常用设备</h3>
        {count ? <span className="pd-n">{count}</span> : null}
        {p && DM.anyMonitor(rows) ? <RangeSwitch range={range} onPick={setRange} /> : null}
        {p ? <button type="button" className={`st-link${DM.anyMonitor(rows) ? '' : ' pd-end'}`} disabled={rs?.phase === 'saving'} onClick={() => void ops.run('node:refresh', { what: 'refresh' })}>刷新</button> : null}
      </div>
      <Receipt s={rs} />
      {err ? <p className="pd-err">设备这一块 Covey 没读出来：{err}</p> : null}
      {p?.error ? <p className="pd-err">devices.json 有问题，先手工改好：{p.error}</p> : null}
      {p ? (
        <div className="pd-list rp-list">
          {DV.hasRows(p)
            ? rows.map((r: SettingsDeviceRow) => <DeviceRow key={r.alias} r={r} ops={ops} now={now} canNode={!!p.can_add} hit={focus === r.alias} range={range} />)
            : p.items.map((n) => <NodeRow key={n.alias} n={n} ops={ops} />)}
          <Pending p={p} />
          {addLine}
        </div>
      ) : null}
      {p && DV.hasRows(p) && can ? <Note text="网页不收密码和私钥：ssh 要能免密登录，钥匙留在 ~/.ssh。只装监控节点不填 ssh 的方式，请到飞书设置卡上拿命令。" /> : null}
    </section>
  );
};

/* ---------- 整段 ---------- */
export const PathsDevices: React.FC = () => {
  const q = useSettings();
  const ops: Ops = useOps();
  const [sp] = useSearchParams();
  const link: PD.PathsLink = PD.parsePathsLink(sp);
  const data = q.data?.data ?? null;
  const repos: SettingsReposPage | null = PD.reposOf(data);
  const nodes: SettingsNodesPage | null = PD.nodesOf(data);
  const reposErr: string = PD.errorOf(data?.repos);
  const nodesErr: string = PD.errorOf(data?.nodes);
  // 链接指到的那一条（或常用设备那一块）：数据到了滚过去一次，同一个链接只滚一次
  const scrolled = useRef<string>('');
  const target: string = link.path ? `pd-path-${link.path}` : link.device ? `pd-device-${link.device}` : link.at === PD.DEVICES_AT ? 'pd-devices' : '';
  useEffect(() => {
    if (!target || scrolled.current === target) return;
    const el: HTMLElement | null = document.getElementById(target);
    if (!el) return;
    scrolled.current = target;
    window.requestAnimationFrame(() => el.scrollIntoView({ block: link.at ? 'start' : 'center', behavior: 'smooth' }));
  }, [target, link.at, repos, nodes]);
  if (q.isLoading) return <p className="mc-empty">读取中…</p>;
  if (!data || !PD.hasPaths(data)) return <p className="mc-empty">Covey 还没推送常用路径和设备（需要部署新版 Covey）。</p>;
  const home: string = PD.homeLine(repos);
  return (
    <div className="pd" data-testid="paths-devices">
      {home ? (
        <div className="pd-home" data-testid="paths-home">
          <span className="pd-k">主目录</span>
          <b className="pd-hv">{home}</b>
          <span className="pd-hn">话题都从这里开工，用到哪个仓库由 Covey 记下</span>
        </div>
      ) : null}
      <DevicesBlock p={nodes} err={nodesErr} ops={ops} focus={link.device} />
      {repos ? <PathsBlock p={repos} ops={ops} focus={link.path} /> : reposErr ? <p className="pd-err">常用路径这一块 Covey 没读出来：{reposErr}</p> : null}
    </div>
  );
};
