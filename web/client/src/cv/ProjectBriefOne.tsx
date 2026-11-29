/* 专项页的「简报」（T971 第二期，主人 11-29 在三版样张里选了 A）：全图、简报、报告并成一页，按持球方分块——
 * 在你手上 / 在负责人手上 / 在跑 / 进展 / 复盘，块里卡得越久越靠前（数据在 briefOne.ts）。
 * 话题之间的联系（主人 11-29 选的）：在你手上、在跑、进展的行里有先后关系的标一句灰字（briefLinks.ts hintOf）；
 * 进展里点 T 号、脉络里点条目打开上下游抽屉；进展可切到「脉络」，竖着按先后排（BriefFlow.tsx）。
 * 紧凑：没事的块压成一行，做完的动作收起，复盘一行、点开看等你最久的几次，完整时间轴在 /report；
 * 电脑右栏是负责人小面板（状态、最近一句、直接发出的输入框，发出后就地看它在想和回复）；
 * 手机第一屏把“在负责人手上”“在跑”各收成一行，点开再看，页尾是和负责人说、规矩和文件的入口。 */
import React, { useCallback, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import type { ReportResponse, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useTurns } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { TopicBadge } from './RoleAvatar';
import { useTick } from './ui';
import { shortWhen, topicHref } from './lib';
import { etaText, firstParagraph, progressNote } from './topicText';
import { ACT_CLS, ACT_ICON, ACT_WORD, briefOf, isDoing, phaseOf, type ActionView, type Brief } from './briefData';
import { named, oneBrief, plainPreview, retroOf, waited, type LeadRow, type OneBrief, type Retro, type RunRow, type YouRow } from './briefOne';
import { actionHint, hintOf, topicHint, type Focus } from './briefLinks';
import { FlowDrawer, FlowView, TChip } from './BriefFlow';
import { ownerQuote, withQuote } from './progressData';
import { buildReport, type ReportModel } from './reportData';
import { useSay } from './Composer';
import './brief.css';
import './briefone.css';

interface Go {
  /** 带着一句话去某个话题的输入框（去那个话题说） */
  topic: (t: SnapshotTopic, quote: string) => void;
  /** 带着一句话去负责人对话 */
  lead: (quote: string) => void;
}

const Since: React.FC<{ at: number; now: number; warn?: boolean }> = ({ at, now, warn }) =>
  at ? <span className={`bo-since${warn ? ' warn' : ''}`}>已等 {waited(now - at)}</span> : null;

/** 在你手上：每条两行——要你做什么、在哪；右边等了多久和一个直达的按钮 */
const YouRows: React.FC<{ rows: YouRow[]; now: number; go: Go; b: Brief }> = ({ rows, now, go, b }) => (
  <>
    {rows.map((r: YouRow) => {
      const quote: string = r.item ? ownerQuote(r.item) : r.topic ? `关于 T${r.topic.number}「${r.topic.title}」` : '';
      const why: string = r.item ? hintOf(b, [r.item.id]) : r.topic ? topicHint(b, r.topic.key) : '';
      return (
        <div key={r.key} className="bo-row you">
          <span className="bo-ic">!</span>
          <span className="bo-txt"><b>{r.what}</b><small>{r.where}</small>{why ? <small className="bo-why">{why}</small> : null}</span>
          <Since at={r.since} now={now} warn />
          <span className="bo-btns">
            {r.kind === 'topic' || r.kind === 'stopped' ? (
              <Link className="btn sm pri" to={topicHref(r.topic as SnapshotTopic)}>{r.kind === 'topic' ? '去回答' : '去看看'}</Link>
            ) : r.topic ? (
              <button type="button" className="btn sm pri" onClick={() => go.topic(r.topic as SnapshotTopic, quote)}>去 T{r.topic.number} 说</button>
            ) : (
              <button type="button" className="btn sm pri" onClick={() => go.lead(quote)}>{r.kind === 'lead' ? '去回答' : '和负责人说'}</button>
            )}
          </span>
        </div>
      );
    })}
  </>
);

const LeadRows: React.FC<{ rows: LeadRow[]; now: number; go: Go }> = ({ rows, now, go }) => (
  <>
    {rows.map((r: LeadRow) => (
      <div key={r.key} className="bo-row lead">
        <span className="bo-ic">◐</span>
        <span className="bo-txt"><b>{r.what}</b>{r.where ? <small>{r.where}</small> : null}</span>
        {r.since ? <span className="bo-since">挂了 {waited(now - r.since)}</span> : null}
        <span className="bo-btns"><button type="button" className="btn sm" onClick={() => go.lead(`请核对收口：${r.what}`)}>催负责人</button></span>
      </div>
    ))}
  </>
);

const RunRows: React.FC<{ rows: RunRow[]; now: number; b: Brief }> = ({ rows, now, b }) => (
  <>
    {rows.map(({ topic: t, slow }: RunRow) => {
      const p = t.progress;
      const total: number = p?.plan_total ?? t.running?.plan_total ?? 0;
      const done: number = p?.plan_total ? (p.plan_done ?? 0) : (t.running?.plan_done ?? 0);
      const note: string = progressNote(p, now).text;
      const start: number = t.running?.started_at ?? t.started_at ?? 0;
      const eta: string = etaText(p?.eta_seconds);
      const why: string = topicHint(b, t.key, true);
      return (
        <Link key={t.key} to={topicHref(t)} className={`bo-row run${slow ? ' slow' : ''}`}>
          <TopicBadge number={t.number} />
          <span className="bo-txt"><b>{t.title}</b><small>{total ? `第 ${Math.min(done + 1, total)}/${total} 步 · ` : ''}{phaseOf(t) || '在做'}{note ? ` · ${note}` : ''}</small>{why ? <small className="bo-why">{why}</small> : null}</span>
          <span className="bo-time">{start ? <span>已做 {waited(now - start)}</span> : null}<em>{eta ? `预计还要${eta.replace(/^约/u, '约 ')}` : slow ? '这一步比平时慢' : '还估不出'}</em></span>
        </Link>
      );
    })}
  </>
);

/** 动作一行：状态、名字、自动那行；负责人那句写了时间，比它已经结束的话题旧就标“可能过时”（在跑的话题一直在更新，不算） */
const ActRow: React.FC<{ v: ActionView; now: number; b: Brief; onPick: (f: Focus) => void }> = ({ v, now, b, onPick }) => {
  const why: string = actionHint(b, v);
  const last: number = v.topics.filter((t: SnapshotTopic) => !isDoing(t)).reduce((m: number, t: SnapshotTopic) => Math.max(m, t.updated_at || 0), 0);
  const stale: boolean = !!v.action.note && !!v.action.at && last > v.action.at + 600;
  return (
    <div className={`bo-act pb-s-${ACT_CLS[v.state]}`}>
      <span className="bo-chip">{ACT_ICON[v.state]} {ACT_WORD[v.state]}</span>
      <span className="bo-txt">
        <b>{v.action.title}</b>
        <small>{named(v.auto, v.items)}</small>
        {why ? <small className="bo-why">{why}</small> : null}
        {v.action.note && v.state !== 'done' ? (
          <small className="bo-note">负责人 {shortWhen(v.action.at, now)}：{v.action.note}{stale ? <i className="bo-stale">可能过时</i> : null}</small>
        ) : null}
        {v.topics.length ? (
          <span className="bf-ts bo-acts-t">{v.topics.slice(0, 8).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}{v.topics.length > 8 ? <i>+{v.topics.length - 8}</i> : null}</span>
        ) : null}
      </span>
    </div>
  );
};

/** 复盘一行：找你几次、返工几次、最长一次等你；点开是等你最久的几次，完整时间轴在报告页 */
const RetroStrip: React.FC<{ r: Retro | null; base: string }> = ({ r, base }) => {
  const [open, setOpen] = useState<boolean>(false);
  return (
    <section className="bo-retro">
      <span className="bo-rt">复盘</span>
      {r ? (
        <>
          <span>找你 <b>{r.asked}</b> 次{r.byLead ? `（负责人代答 ${r.byLead}）` : ''}</span>
          <span>返工 <b>{r.rework}</b></span>
          {r.longest[0] ? <span>最长一次等你 <b>{waited(r.longest[0].sec)}</b>（{r.longest[0].who}）</span> : null}
        </>
      ) : <span className="bo-muted">还没有数</span>}
      {r?.longest.length ? <button type="button" className="bo-more" onClick={() => setOpen(!open)}>{open ? '收起' : '等你最久的几次 ›'}</button> : null}
      <Link className={`bo-more${r?.longest.length ? ' bo-more2' : ''}`} to={`${base}/report`}>时间轴 ›</Link>
      {open && r ? <div className="bo-top3">{r.longest.map((x, i) => <span key={i}>第 {i + 1} 长：{x.who} 等你 {waited(x.sec)}</span>)}</div> : null}
    </section>
  );
};

const Block: React.FC<{ title: string; n: number; tone: string; empty: string; children?: React.ReactNode }> = ({ title, n, tone, empty, children }) => (
  <section className={`bo-blk ${tone}${n ? '' : ' empty'}`}>
    <h3>{title}<em>{n}</em>{!n ? <span className="bo-muted">{empty}</span> : null}</h3>
    {n ? children : null}
  </section>
);

/** 负责人小面板（电脑右栏）：状态、最近一句、直接发出的输入框（发出后在这里看它在想、它的回复）、规矩和资料 */
const LeadPanel: React.FC<{ lead: SnapshotTopic; p: SnapshotProject; base: string; now: number }> = ({ lead, p, base, now }) => {
  const [text, setText] = useState<string>('');
  const [sentAt, setSentAt] = useState<number>(0);
  const { data } = useTurns(lead.key);
  const say = useSay(lead.key);
  const turns: TurnView[] = data?.turns ?? [];
  const lastSeq: number = turns.reduce((m: number, t: TurnView) => Math.max(m, t.seq), 0);
  const reply: TurnView | undefined = [...turns].reverse().find((t: TurnView) => t.role === 'agent');
  const thinking: boolean = turns.some((t: TurnView) => t.status === 'running') || !!lead.running;
  const answered: boolean = !!reply && !!sentAt && (reply.ended_at ?? 0) >= sentAt && !thinking;
  const send = (): void => {
    if (!text.trim()) return;
    say(text, lastSeq);
    setText('');
    setSentAt(Math.floor(Date.now() / 1000));
  };
  // 最近一句是纯文本预览：回复里的 **加粗**、`代码`、标题和列表记号去掉（主人 11-29 看到一排星号）
  const words: string = plainPreview(reply?.body ? firstParagraph(reply.body) : lead.latest);
  return (
    <aside className="bo-rail">
      <h3>负责人<span className="bo-muted"> · {thinking ? '在想' : '空闲'}</span></h3>
      {sentAt && !answered ? <div className="bo-sent">已发出 · {thinking ? '负责人在想…' : '等负责人接手'}</div> : null}
      {words ? (
        <div className="bo-latest">
          <small>{answered ? '它刚回你' : '最近一句'} · {shortWhen(reply?.ended_at ?? lead.updated_at, now)}</small>
          <p>{words}</p>
          <Link to={`${base}/chat`}>完整对话 ›</Link>
        </div>
      ) : <p className="bo-muted">负责人还没说过话</p>}
      <textarea
        className="bo-input"
        value={text}
        placeholder="对负责人说一句…（Ctrl+Enter 发出，回复就在这里）"
        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); }}
        rows={3}
      />
      <div className="bo-railfoot">
        <span>规矩 {p.memory?.length ?? 0} 条 · 资料 {p.library?.length ?? 0} 份</span>
        <button type="button" className="btn sm pri" disabled={!text.trim()} onClick={send}>发出</button>
      </div>
    </aside>
  );
};

export const ProjectBriefOne: React.FC<{ p: SnapshotProject; snap: SnapshotResponse; lead: SnapshotTopic | undefined; base: string; rep?: ReportResponse; topics: SnapshotTopic[] }> = ({ p, snap, lead, base, rep, topics }) => {
  const desktop: boolean = useIsDesktop();
  const now: number = useTick(30000);
  const nav = useNavigate();
  const [doneOpen, setDoneOpen] = useState<boolean>(false);
  const [openLead, setOpenLead] = useState<boolean>(false);
  const [openRun, setOpenRun] = useState<boolean>(false);
  // 进展的两种看法：列表（默认，紧凑）、脉络（竖着按先后排）；点 T 号或条目打开上下游抽屉
  const [view, setView] = useState<'list' | 'flow'>('list');
  const [focus, setFocus] = useState<Focus | null>(null);
  const close = useCallback((): void => setFocus(null), []);
  const b: Brief = useMemo(() => briefOf(p, snap, now), [p, snap, now]);
  const o: OneBrief = useMemo(() => oneBrief(b, p, snap, now), [b, p, snap, now]);
  const model: ReportModel | null = useMemo(() => (rep ? buildReport(rep, topics, lead, now, p.started_at) : null), [rep, topics, lead, now, p.started_at]);
  const retro: Retro | null = useMemo(() => retroOf(model), [model]);
  const go: Go = {
    topic: (t: SnapshotTopic, quote: string) => { setDraft(t.key, withQuote(quote, getDraft(t.key))); nav(topicHref(t)); },
    lead: (quote: string) => { if (lead) setDraft(lead.key, withQuote(quote, getDraft(lead.key))); nav(`${base}/chat`); },
  };
  const longestLead: number = o.lead.reduce((m: number, r: LeadRow) => Math.max(m, r.since ? now - r.since : 0), 0);
  const slowN: number = o.run.filter((r: RunRow) => r.slow).length;
  // 手机：负责人手上、在跑各收成一行，点开再看；电脑：有事就展开，两样都没有时压成一行
  const line = (title: string, n: number, hint: React.ReactNode, open: boolean, toggle: () => void, tone: string, body: React.ReactNode): React.ReactNode => (
    <section className={`bo-blk ${tone}${open ? '' : ' empty'}`}>
      <button type="button" className="bo-line" onClick={toggle}><b>{title} {n}</b>{hint}<i>{open ? '收起' : '›'}</i></button>
      {open ? body : null}
    </section>
  );
  const middle: React.ReactNode = !o.lead.length && !o.run.length ? (
    <section className="bo-band"><span><b>在负责人手上 0</b> 没有待核对</span><span><b>在跑 0</b> {b.members.length ? '没有话题在跑' : '还没有话题'}</span></section>
  ) : desktop ? (
    <>
      <Block title="在负责人手上" n={o.lead.length} tone="lead" empty="没有待核对"><LeadRows rows={o.lead} now={now} go={go} /></Block>
      <Block title="在跑" n={o.run.length} tone="run" empty="没有话题在跑"><RunRows rows={o.run} now={now} b={b} /></Block>
    </>
  ) : (
    <>
      {o.lead.length ? line('在负责人手上', o.lead.length, <span className="bo-muted">{longestLead ? `最久挂了 ${waited(longestLead)}` : ''}</span>, openLead, () => setOpenLead(!openLead), 'lead', <LeadRows rows={o.lead} now={now} go={go} />) : null}
      {o.run.length ? line('在跑', o.run.length, <span className={slowN ? 'bo-since warn' : 'bo-muted'}>{slowN ? `${slowN} 个比平时慢` : '都正常'}</span>, openRun, () => setOpenRun(!openRun), 'run', <RunRows rows={o.run} now={now} b={b} />) : null}
    </>
  );
  return (
    <div className="bo">
      <div className="bo-main">
        <header className="bo-head">
          <span className={`bo-hold ${o.hold}`}>● {o.holdWords}</span>
          <span className="bo-goal">在你手上 {o.you.length} · 在负责人手上 {o.lead.length} · 在跑 {o.run.length}{b.actions.length ? ` · 做完 ${o.done.length}/${b.actions.length} 个动作` : ''}</span>
        </header>
        <Block title="在你手上" n={o.you.length} tone="you" empty="没有卡在你这的"><YouRows rows={o.you} now={now} go={go} b={b} /></Block>
        {middle}
        <section className="bo-blk prog">
          <h3>进展{b.actions.length ? <em>{o.done.length}/{b.actions.length} 做完</em> : null}
            {b.actions.length ? <span className="bo-bar">{(['owner', 'check', 'doing', 'next', 'done'] as const).map((s) => (b.counts[s] ? <i key={s} className={`pb-s-${ACT_CLS[s]}`} style={{ flex: b.counts[s] }} /> : null))}</span> : null}
            {b.ctx.items.size ? (
              <span className="bo-view" role="tablist" aria-label="进展的看法">
                <button type="button" role="tab" aria-selected={view === 'list'} className={view === 'list' ? 'on' : ''} onClick={() => setView('list')}>列表</button>
                <button type="button" role="tab" aria-selected={view === 'flow'} className={view === 'flow' ? 'on' : ''} onClick={() => setView('flow')}>脉络</button>
              </span>
            ) : null}
          </h3>
          {view === 'flow' ? (
            <FlowView b={b} picked={focus && 'item' in focus ? focus.item : ''} onPick={setFocus} />
          ) : (
            <>
              {!b.actions.length ? <div className="bo-muted">负责人还没把目标拆成动作{b.members.length ? `；专项里有 ${b.members.length} 个话题` : ''}</div> : null}
              {o.open.map((v: ActionView) => <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />)}
              {o.done.length ? <button type="button" className="bo-fold" onClick={() => setDoneOpen(!doneOpen)}>{doneOpen ? '收起做完的' : `做完 ${o.done.length} 个动作 ›`}</button> : null}
              {doneOpen ? o.done.map((v: ActionView) => <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />) : null}
              {b.actions.length && b.unmapped.length ? <div className="bo-muted bo-un">没归到条目的话题 {b.unmapped.length} 个</div> : null}
            </>
          )}
        </section>
        <RetroStrip r={retro} base={base} />
        {desktop ? null : (
          <div className="bo-foot">
            <Link className="bo-say" to={`${base}/chat`}>对负责人说一句…</Link>
            {lead ? <Link className="bo-more" to={`${base}/rail`}>规矩、资料和文件 ›</Link> : null}
          </div>
        )}
      </div>
      {desktop && lead ? <LeadPanel lead={lead} p={p} base={base} now={now} /> : null}
      {focus ? <FlowDrawer b={b} focus={focus} onPick={setFocus} onClose={close} /> : null}
    </div>
  );
};

export default ProjectBriefOne;
