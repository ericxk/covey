/* 简报里“话题和话题之间的联系”的两样界面（数据在 briefLinks.ts）：
 * - FlowView：进展区切到「脉络」时的竖向脉络。有先后关系的条目按深度从上往下一层一层排，只在真有前置/解锁的条目之间画线；
 *   没有先后关系的按动作归组放在下面。悬停或点选一个条目，它的整条上下游主线亮起、其余压暗；点选同时打开上下游抽屉。
 * - FlowDrawer：上下游抽屉。上游前置 → 当前交付 → 下游解锁，关联的条目、话题点了就换成看它；顶上「打开话题」才离开简报。
 * 宽度跟着容器走（电脑、手机一样竖着排），没有横向拖动。 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { SnapshotTopic } from '@shared/api.interface';
import { ACT_CLS, ITEM_ICON, TONE_CLS, lastWord, phaseOf, stepLine, toneWordOf, type Brief, type GEdge } from './briefData';
import { chainOf, edgeOnChain, flowItem, flowMap, flowOf, onChain, type Flow, type FlowItem, type FlowMap, type Focus } from './briefLinks';
import { listTone } from './topicText';
import { topicHref } from './lib';
import { cut } from './progressData';

/** 话题的 T 号，带状态色；给了 onPick 就是按钮（点了看它的上下游） */
export const TChip: React.FC<{ t: SnapshotTopic; onPick?: (f: Focus) => void }> = ({ t, onPick }) => {
  const cls = `bf-t pb-s-${TONE_CLS[listTone(t)]}`;
  const title = `T${t.number} ${t.title} · ${toneWordOf(t)}`;
  return onPick ? (
    <button type="button" className={cls} title={title} onClick={(e: React.MouseEvent) => { e.stopPropagation(); onPick({ topic: t.key }); }}>T{t.number}</button>
  ) : <span className={cls} title={title}>T{t.number}</span>;
};

/* ---- 竖向脉络 ---- */
interface Line {
  e: GEdge;
  d: string;
}

export const FlowView: React.FC<{ b: Brief; picked: string; onPick: (f: Focus) => void }> = ({ b, picked, onPick }) => {
  const map: FlowMap = useMemo(() => flowMap(b), [b]);
  const [hover, setHover] = useState<string>('');
  const box = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<string, HTMLElement>());
  const [lines, setLines] = useState<Line[]>([]);
  const focus: string = hover || picked;
  const chain = useMemo(() => (focus && b.ctx.items.has(focus) ? chainOf(b, focus) : null), [b, focus]);
  // 连线：量出每个条目在容器里的位置，从前置的下沿中点连到后面那项的上沿中点；容器宽度一变就重量
  const measure = useCallback((): void => {
    const root: HTMLDivElement | null = box.current;
    if (!root) return;
    const r: DOMRect = root.getBoundingClientRect();
    const out: Line[] = [];
    for (const e of map.edges) {
      const a: HTMLElement | undefined = nodes.current.get(e.from);
      const z: HTMLElement | undefined = nodes.current.get(e.to);
      if (!a || !z) continue;
      const p: DOMRect = a.getBoundingClientRect();
      const q: DOMRect = z.getBoundingClientRect();
      const x1: number = p.left + p.width / 2 - r.left;
      const y1: number = p.bottom - r.top;
      const x2: number = q.left + q.width / 2 - r.left;
      const y2: number = q.top - r.top;
      if (y2 <= y1) continue; // 成环时同层或往回的线不画
      const k: number = Math.max(12, (y2 - y1) / 2);
      out.push({ e, d: `M${x1.toFixed(1)},${y1.toFixed(1)} C${x1.toFixed(1)},${(y1 + k).toFixed(1)} ${x2.toFixed(1)},${(y2 - k).toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}` });
    }
    setLines(out);
  }, [map]);
  useLayoutEffect(() => {
    measure();
    const root: HTMLDivElement | null = box.current;
    if (!root || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => measure());
    ro.observe(root);
    return () => ro.disconnect();
  }, [measure]);
  const node = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const dim: boolean = !!chain && !onChain(chain, id);
    return (
      <div
        key={id}
        ref={(el: HTMLDivElement | null) => { if (el) nodes.current.set(id, el); else nodes.current.delete(id); }}
        role="button"
        tabIndex={0}
        className={`bf-node pb-k-${it.kind}${dim ? ' dim' : ''}${chain?.self.has(id) ? ' on' : ''}`}
        title={`${it.name} · ${it.word}`}
        onMouseEnter={() => setHover(id)}
        onMouseLeave={() => setHover('')}
        onClick={() => onPick({ item: id })}
        onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick({ item: id }); } }}
      >
        <span className="bf-ic">{ITEM_ICON[it.kind]}</span>
        <span className="bf-nm">{it.name}</span>
        {it.topics.length ? <span className="bf-ts">{it.topics.slice(0, 3).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}{it.topics.length > 3 ? <i>+{it.topics.length - 3}</i> : null}</span> : null}
      </div>
    );
  };
  if (!b.ctx.items.size) return <div className="bo-muted bf-none">负责人还没写目标检查表，脉络里没有可排的条目</div>;
  return (
    <div className="bf">
      {map.linked ? (
        <div className="bf-map" ref={box}>
          <svg className="bf-lines" aria-hidden="true">
            {lines.map(({ e, d }: Line) => <path key={`${e.from}>${e.to}`} d={d} className={chain ? (edgeOnChain(chain, e) ? 'on' : 'dim') : ''} />)}
          </svg>
          {map.layers.map((l) => (
            <div key={l.depth} className="bf-layer">
              <span className="bf-step">{l.depth === 0 ? '先做' : `第 ${l.depth + 1} 步`}</span>
              <div className="bf-row">{l.ids.map(node)}</div>
            </div>
          ))}
        </div>
      ) : <div className="bo-muted bf-none">负责人还没给条目写先后依赖，下面按动作分组列出</div>}
      {map.loose.length ? (
        <div className="bf-loose">
          {map.linked ? <span className="bf-step">没有先后关系的</span> : null}
          {map.loose.map((g) => (
            <div key={g.title} className="bf-grp">
              <small>{g.title}</small>
              <div className="bf-row">{g.ids.map(node)}</div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
};

/* ---- 上下游抽屉 ---- */
const ItemRow: React.FC<{ it: FlowItem; onPick: (f: Focus) => void; current?: boolean }> = ({ it, onPick, current }) => (
  <div className={`bf-it pb-k-${it.kind}${current ? ' cur' : ''}`}>
    <button type="button" className="bf-itn" onClick={() => onPick({ item: it.id })} disabled={current}>
      <span className="bf-ic">{ITEM_ICON[it.kind]}</span>
      <span>{it.name}</span>
      <em>{it.word}</em>
    </button>
    {it.gap && current ? <small>{cut(it.gap, 80)}</small> : null}
    {it.topics.length ? <span className="bf-ts">{it.topics.map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}</span> : null}
  </div>
);

export const FlowDrawer: React.FC<{ b: Brief; focus: Focus; onPick: (f: Focus) => void; onClose: () => void }> = ({ b, focus, onPick, onClose }) => {
  const f: Flow = useMemo(() => flowOf(b, focus), [b, focus]);
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    const key = (e: KeyboardEvent): void => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [onClose]);
  useEffect(() => { panel.current?.focus(); }, [focus]);
  const t: SnapshotTopic | undefined = f.topic;
  const now: string = t ? [stepLine(t), phaseOf(t)].filter(Boolean).join(' · ') || lastWord(t) : '';
  return (
    <div className="bf-scrim" onClick={onClose} role="presentation">
      <aside className="bf-drawer" ref={panel} tabIndex={-1} role="dialog" aria-label="上下游" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <header className="bf-dh">
          <span className="bf-dt">
            {t ? <><TChip t={t} /> <b>{t.title}</b><small>{toneWordOf(t)}</small></> : f.item ? <><b>{f.item.name}</b><small>{f.item.word}</small></> : <b>找不到这一项</b>}
          </span>
          {t ? <Link className="btn sm pri" to={topicHref(t)}>打开话题</Link> : null}
          <button type="button" className="btn sm" onClick={onClose} aria-label="关上">✕</button>
        </header>
        <section className="bf-sec">
          <h4>上游前置</h4>
          {f.up.length ? f.up.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '没有前置，可以直接做' : '—'}</p>}
          {f.upMore ? <p className="bo-muted">再往前还有 {f.upMore} 项</p> : null}
        </section>
        <section className="bf-sec cur">
          <h4>当前交付</h4>
          {f.self.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} current={!t || f.self.length === 1} />)}
          {t && !f.self.length ? <p className="bo-muted">这个话题还没挂到检查表条目上</p> : null}
          {f.acts.length ? (
            <p className="bf-acts">动作：{f.acts.map((a, i: number) => <span key={i} className={`pb-s-${ACT_CLS[a.state]}`}>「{a.title}」<em>{a.word}</em></span>)}</p>
          ) : null}
          {t && now ? <p className="bf-now">{cut(now, 120)}</p> : null}
        </section>
        <section className="bf-sec">
          <h4>下游解锁</h4>
          {f.down.length ? f.down.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '做完不解锁别的条目' : '—'}</p>}
          {f.downMore ? <p className="bo-muted">再往后还有 {f.downMore} 项</p> : null}
        </section>
      </aside>
    </div>
  );
};
