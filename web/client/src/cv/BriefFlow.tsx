/* 简报里“话题和话题之间的联系”的两样界面（数据在 briefLinks.ts）：
 * - FlowView：进展区切到「脉络」时的样子（用户 11-29 定）。默认是 D 前沿优先（FrontierView）：做完的缩成一排小点，
 *   能动或卡着的条目（前沿）是醒目的卡片，下面是“接下来”和一行“再往后”；右上角「全景 ›」切到 B 紧凑整图（CompactMap）：
 *   串行的条目同一行用 → 连着，做完的是低对比小胶囊，没做完的高亮，只画传递约简后的线。看哪种只记在页面上，不进地址。
 *   两种都能悬停或点选一项：它的整条上下游主线亮起、其余压暗；点选打开上下游抽屉。
 * - FlowDrawer：上下游抽屉。上游前置 → 当前交付 → 下游解锁，关联的条目、话题点了就换成看它；顶上「打开话题」才离开简报。
 * 宽度跟着容器走（电脑、手机一样），没有横向拖动。条目一律写名字（没有短标题时截短完成标准，全文另起一行），不露编号。 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { ACT_CLS, TONE_CLS, lastWord, phaseOf, stepLine, toneWordOf, type ActionView, type Brief, type GEdge } from './briefData';
import {
  STATE_RANK, STATE_WORD, chainOf, chainSegments, doneOrder, edgeOnChain, flowItem, flowOf, frontierOf, itemState, onChain, quoteItem, relLine,
  type ChainMap, type Flow, type FlowItem, type Focus, type Frontier, type ItemState,
} from './briefLinks';
import { listTone } from './topicText';
import { topicHref } from './lib';
import { byId, cut } from './progressData';
import { StateIcon } from './StateIcon';

/** 话题的 T 号，带状态色；给了 onPick 就是按钮（点了看它的上下游） */
export const TChip: React.FC<{ t: SnapshotTopic; onPick?: (f: Focus) => void }> = ({ t, onPick }) => {
  const cls = `bf-t pb-s-${TONE_CLS[listTone(t)]}`;
  const title = `T${t.number} ${t.title} · ${toneWordOf(t)}`;
  return onPick ? (
    <button type="button" className={cls} title={title} onClick={(e: React.MouseEvent) => { e.stopPropagation(); onPick({ topic: t.key }); }}>T{t.number}</button>
  ) : <span className={cls} title={title}>T{t.number}</span>;
};

/* ---- 脉络：D 前沿优先（默认）+ 全景 B ---- */
interface Line {
  e: GEdge;
  d: string;
}
interface FlowProps {
  b: Brief;
  /** 抽屉里正在看的条目（点选的），主线跟着它亮 */
  picked: string;
  onPick: (f: Focus) => void;
}

/** 悬停的（没有就点选的）条目的整条上下游主线 */
function useChain(b: Brief, picked: string): { chain: ReturnType<typeof chainOf> | null; hoverOf: (id: string) => { onMouseEnter: () => void; onMouseLeave: () => void } } {
  const [hover, setHover] = useState<string>('');
  const focus: string = hover || picked;
  const chain = useMemo(() => (focus && b.ctx.items.has(focus) ? chainOf(b, focus) : null), [b, focus]);
  const hoverOf = useCallback((id: string) => ({ onMouseEnter: () => setHover(id), onMouseLeave: () => setHover('') }), []);
  return { chain, hoverOf };
}
/** 能点的一块（卡片、胶囊、小点）：回车和空格也算点 */
const pickProps = (id: string, onPick: (f: Focus) => void) => ({
  role: 'button' as const,
  tabIndex: 0,
  onClick: () => onPick({ item: id }),
  onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick({ item: id }); } },
});
const actOf = (b: Brief, id: string): ActionView | undefined => b.actions.find((v: ActionView) => v.action.items.includes(id));
const actN = (b: Brief, id: string): number => actOf(b, id)?.n ?? Number.MAX_SAFE_INTEGER;

/** D 前沿优先：做完 n/N 的小点轨 → 前沿卡片 → 接下来 → 再往后 */
export const FrontierView: React.FC<FlowProps & { onPan: () => void }> = ({ b, picked, onPick, onPan }) => {
  const { chain, hoverOf } = useChain(b, picked);
  const fr: Frontier = useMemo(() => frontierOf(b), [b]);
  const done: string[] = useMemo(() => doneOrder(b), [b]);
  const dim = (id: string): string => (chain && !onChain(chain, id) ? ' dim' : '');
  const front: string[] = [...fr.front].sort((x: string, y: string) => STATE_RANK[itemState(b, x)] - STATE_RANK[itemState(b, y)] || actN(b, x) - actN(b, y) || byId(x, y));
  const card = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const st: ItemState = itemState(b, id);
    const v: ActionView | undefined = actOf(b, id);
    return (
      <div key={id} className={`fd-card st-${st}${dim(id)}`} title={it.criterion} {...pickProps(id, onPick)} {...hoverOf(id)}>
        <div className="fd-top">
          <span className="fd-st">● {STATE_WORD[st]}</span>
          <b className="lbl">{it.name}</b>
          {it.topics.slice(0, 2).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}
          {it.topics.length > 2 ? <i className="fd-more">+{it.topics.length - 2}</i> : null}
        </div>
        {it.titled ? null : <div className="fd-crit">完成标准：{cut(it.criterion, 80)}</div>}
        <div className="fd-rel">{relLine(b, id)}</div>
        {it.gap ? <div className="fd-gap">缺口：{cut(it.gap, 90)}</div> : null}
        {v ? <div className="fd-act">动作「{v.action.title}」</div> : null}
      </div>
    );
  };
  return (
    <div className="fd">
      <div className="fd-done">
        <b><StateIcon k="done" size={12} /> 做完 {done.length}/{b.ctx.items.size}</b>
        {done.length ? (
          <span className="fd-dots">
            {done.map((id: string) => {
              const it: FlowItem = flowItem(b, id);
              return <span key={id} className={`fd-dot ${it.kind}${dim(id)}`} title={`${it.name} · ${it.word}`} aria-label={it.name} {...pickProps(id, onPick)} {...hoverOf(id)} />;
            })}
          </span>
        ) : null}
        {done.length ? <span className="fd-note">按完成顺序</span> : null}
        <button type="button" className="fd-pan" onClick={onPan}>全部依赖 ›</button>
      </div>
      {front.length ? (
        <>
          <div className="fd-h">当前重点 · {front.length} 项</div>
          <div className="fd-cards">{front.map(card)}</div>
        </>
      ) : <div className="fd-h">全部条目已做完</div>}
      {fr.next.length ? (
        <div className="fd-next">
          <span>↓ 接下来</span>
          {[...fr.next].sort((x: string, y: string) => actN(b, x) - actN(b, y) || byId(x, y)).map((id: string) => {
            const it: FlowItem = flowItem(b, id);
            return (
              <span key={id} className={`fd-chip${dim(id)}`} title={`${it.name} · ${relLine(b, id)}`} {...pickProps(id, onPick)} {...hoverOf(id)}>
                <span className="fd-ring" /><span className="lbl">{it.name}</span>
                {it.topics[0] ? <TChip t={it.topics[0]} /> : null}
              </span>
            );
          })}
        </div>
      ) : null}
      {fr.later.length ? (
        <div className="fd-later">后续 {fr.later.length} 项：{fr.later.slice(0, 4).map((id: string) => quoteItem(b, id, 10)).join(' → ')}{fr.later.length > 4 ? ' …' : ''}</div>
      ) : null}
    </div>
  );
};

/** 全景 B：按深度一行一行不硬折行（宽层横向平滑滚动），多条出入边按对方横坐标排序分散落点防交叉打架；做完的低对比极浅细线，未完成关键路径与悬停上下游高亮 */
export const CompactMap: React.FC<FlowProps & { onBack: () => void }> = ({ b, picked, onPick, onBack }) => {
  const { chain, hoverOf } = useChain(b, picked);
  const cm: ChainMap = useMemo(() => chainSegments(b), [b]);
  const box = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<string, HTMLElement>());
  const [lines, setLines] = useState<Line[]>([]);
  const [svgSize, setSvgSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const finished = (id: string): boolean => ['done', 'gone'].includes(itemState(b, id));
  const measure = useCallback((): void => {
    const root: HTMLDivElement | null = box.current;
    if (!root) return;
    const r: DOMRect = root.getBoundingClientRect();
    const w: number = Math.max(root.scrollWidth, Math.ceil(r.width));
    const h: number = Math.max(root.scrollHeight, Math.ceil(r.height));
    setSvgSize((cur) => (cur.w === w && cur.h === h ? cur : { w, h }));

    interface RawEdge {
      e: GEdge;
      p: DOMRect;
      q: DOMRect;
      px: number;
      qx: number;
    }
    const raw: RawEdge[] = [];
    const outMap = new Map<string, RawEdge[]>();
    const inMap = new Map<string, RawEdge[]>();
    for (const e of cm.edges) {
      const a: HTMLElement | undefined = nodes.current.get(e.from);
      const z: HTMLElement | undefined = nodes.current.get(e.to);
      if (!a || !z) continue;
      const p: DOMRect = a.getBoundingClientRect();
      const q: DOMRect = z.getBoundingClientRect();
      if (q.top <= p.bottom + 2) continue;
      const item: RawEdge = { e, p, q, px: p.left + p.width / 2, qx: q.left + q.width / 2 };
      raw.push(item);
      const outs: RawEdge[] = outMap.get(e.from) ?? [];
      outs.push(item);
      outMap.set(e.from, outs);
      const ins: RawEdge[] = inMap.get(e.to) ?? [];
      ins.push(item);
      inMap.set(e.to, ins);
    }
    // 同一节点的多条出边/入边按对方横坐标从左到右排开，落在节点中段 22%–78% 宽度内，避免多根蓝线糊成一团或交叉打架
    for (const list of outMap.values()) list.sort((a: RawEdge, c: RawEdge) => a.qx - c.qx);
    for (const list of inMap.values()) list.sort((a: RawEdge, c: RawEdge) => a.px - c.px);
    const portX = (rect: DOMRect, idx: number, total: number): number => {
      if (total <= 1) return rect.left + rect.width / 2 - r.left;
      const frac: number = 0.22 + (0.56 * (idx + 0.5)) / total;
      return rect.left + rect.width * frac - r.left;
    };
    const out: Line[] = raw.map((item: RawEdge) => {
      const outs: RawEdge[] = outMap.get(item.e.from) ?? [item];
      const ins: RawEdge[] = inMap.get(item.e.to) ?? [item];
      const x1: number = portX(item.p, outs.indexOf(item), outs.length);
      const y1: number = item.p.bottom - r.top + 1;
      const x2: number = portX(item.q, ins.indexOf(item), ins.length);
      const y2: number = item.q.top - r.top - 1;
      const dy: number = Math.max(18, y2 - y1);
      const k: number = Math.min(dy * 0.52, Math.max(16, dy * 0.45));
      return {
        e: item.e,
        d: `M${x1.toFixed(1)},${y1.toFixed(1)} C${x1.toFixed(1)},${(y1 + k).toFixed(1)} ${x2.toFixed(1)},${(y2 - k).toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}`,
      };
    });
    setLines(out);
  }, [cm]);
  useLayoutEffect(() => {
    measure();
    const raf: number = window.requestAnimationFrame(measure);
    const root: HTMLDivElement | null = box.current;
    if (!root || typeof ResizeObserver === 'undefined') return () => window.cancelAnimationFrame(raf);
    const ro = new ResizeObserver(() => measure());
    ro.observe(root);
    return () => {
      window.cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, [measure]);
  const ref = (id: string) => (el: HTMLElement | null) => { if (el) nodes.current.set(id, el); else nodes.current.delete(id); };
  const el = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const st: ItemState = itemState(b, id);
    const dim: string = chain && !onChain(chain, id) ? ' dim' : '';
    if (finished(id)) {
      return <span key={id} ref={ref(id)} className={`fm-pill ${st}${dim}`} title={`${it.name} · ${it.word}`} {...pickProps(id, onPick)} {...hoverOf(id)}><i /><span className="lbl">{it.name}</span></span>;
    }
    return (
      <span key={id} ref={ref(id)} className={`fm-card st-${st}${dim}${chain?.self.has(id) ? ' on' : ''}`} title={it.criterion} {...pickProps(id, onPick)} {...hoverOf(id)}>
        <span className="fd-st">●</span><span className="lbl">{it.name}</span>
        {it.topics.slice(0, 2).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}
        <small>{STATE_WORD[st]}</small>
      </span>
    );
  };
  const nDone: number = [...b.ctx.items.keys()].filter(finished).length;
  const lineCls = (e: GEdge): string => (chain ? (edgeOnChain(chain, e) ? 'on' : 'dim') : !finished(e.from) || !finished(e.to) ? 'hot' : 'done');
  const lineRank = (cls: string): number => (cls === 'on' ? 3 : cls === 'hot' ? 2 : cls === 'done' ? 1 : 0);
  const sortedLines = [...lines].sort((a: Line, c: Line) => lineRank(lineCls(a.e)) - lineRank(lineCls(c.e)));
  return (
    <div className="fm">
      <div className="fd-done">
        <button type="button" className="fd-back" onClick={onBack}>‹ 返回重点</button>
        <b>全部依赖 · 做完 {nDone}/{b.ctx.items.size}</b>
      </div>
      {cm.rows.length ? null : <div className="bo-muted bf-none">暂未配置前后依赖</div>}
      <div className="fm-scroll" data-testid="brief-flow-scroll">
        <div className="fm-map" ref={box} data-testid="brief-flow-map">
          <svg className="fm-lines" width={svgSize.w || undefined} height={svgSize.h || undefined} aria-hidden="true">
            {sortedLines.map(({ e, d }: Line) => <path key={`${e.from}>${e.to}`} d={d} className={lineCls(e)} />)}
          </svg>
          {cm.rows.map((segs: string[][], i: number) => (
            <div key={i} className="fm-row">
              {segs.map((seg: string[]) => (
                <span key={seg[0]} className="fm-seg">
                  {seg.map((id: string, k: number) => <React.Fragment key={id}>{k ? <span className="fm-arr">→</span> : null}{el(id)}</React.Fragment>)}
                </span>
              ))}
            </div>
          ))}
          {cm.loose.length ? (
            <div className="fm-row fm-loose">{cm.rows.length ? <span className="fm-loosehd">没有先后的</span> : null}{cm.loose.map(el)}</div>
          ) : null}
        </div>
      </div>
    </div>
  );
};

/** 进展区的「脉络」：默认前沿，一键切全景；看哪种只记在页面上（换专项时整页重建，回到前沿） */
export const FlowView: React.FC<FlowProps> = (props: FlowProps) => {
  const [pan, setPan] = useState<boolean>(false);
  if (!props.b.ctx.items.size) return <div className="bo-muted bf-none">负责人还没写目标检查表，脉络里没有可排的条目</div>;
  return pan ? <CompactMap {...props} onBack={() => setPan(false)} /> : <FrontierView {...props} onPan={() => setPan(true)} />;
};

/* ---- 上下游抽屉 ---- */
const ItemRow: React.FC<{ it: FlowItem; onPick: (f: Focus) => void; current?: boolean }> = ({ it, onPick, current }) => (
  <div className={`bf-it pb-k-${it.kind}${current ? ' cur' : ''}`}>
    <button type="button" className="bf-itn" onClick={() => onPick({ item: it.id })} disabled={current}>
      <span className="bf-ic"><StateIcon k={it.kind} size={11} /></span>
      <span>{it.name}</span>
      <em>{it.word}</em>
    </button>
    {current && !it.titled && it.criterion ? <small>完成标准：{cut(it.criterion, 200)}</small> : null}
    {it.gap && current ? <small>缺口：{cut(it.gap, 120)}</small> : null}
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
          <button type="button" className="btn sm" onClick={onClose} aria-label="关上"><X size={14} aria-hidden="true" /></button>
        </header>
        <section className="bf-sec">
          <h4>前置依赖</h4>
          {f.up.length ? f.up.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '无前置依赖' : '—'}</p>}
          {f.upMore ? <p className="bo-muted">更上游还有 {f.upMore} 项</p> : null}
        </section>
        <section className="bf-sec cur">
          <h4>当前目标</h4>
          {f.self.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} current={!t || f.self.length === 1} />)}
          {t && !f.self.length ? <p className="bo-muted">该话题暂未关联检查表条目</p> : null}
          {f.acts.length ? (
            <p className="bf-acts">动作：{f.acts.map((a, i: number) => <span key={i} className={`pb-s-${ACT_CLS[a.state]}`}>「{a.title}」<em>{a.word}</em></span>)}</p>
          ) : null}
          {t && now ? <p className="bf-now">{cut(now, 120)}</p> : null}
        </section>
        <section className="bf-sec">
          <h4>后续影响</h4>
          {f.down.length ? f.down.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '无后续依赖' : '—'}</p>}
          {f.downMore ? <p className="bo-muted">后续还有 {f.downMore} 项</p> : null}
        </section>
      </aside>
    </div>
  );
};
