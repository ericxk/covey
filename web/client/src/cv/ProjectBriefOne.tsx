/* 专项页的「简报」（T971 第二期，用户 11-29 在三版样张里选了 A）：全图、简报、报告并成一页，按持球方分块——
 * 在你手上 / 在负责人手上 / 在跑 / 进展 / 复盘，块里卡得越久越靠前（数据在 briefOne.ts）。
 * 话题之间的联系（用户 11-29 选的）：在你手上、在跑、进展的行里有先后关系的标一句灰字（briefLinks.ts hintOf）；
 * 进展里点 T 号、脉络里点条目打开上下游抽屉；进展可切到「脉络」，竖着按先后排（BriefFlow.tsx）。
 * 紧凑：没事的块不画（数在顶上那行），做完的动作收起；进展下面直接是复盘 · 时间轴和两块明细（用户 11-29：不要再点一下才出来，
 * ProjectReport.tsx ProjectTimeline），在主栏里、右栏负责人面板一路跟着，顶上「时间轴 ↓」一下滚过去；进展的列表 / 脉络记住上次选的；
 * 电脑右栏是负责人小面板（状态、最近一句、直接发出的输入框，发出后就地看它在想和回复）；
 * 手机第一屏把“在负责人手上”“在跑”各收成一行，点开再看，页尾是和负责人说、子话题与文件的入口。
 * 手机（手机端重构第 3 批）：顶上一句状态摘要（等你 / 待核对 / 在做的数只写这一次）加要你处理的行动卡，块和块之间是发丝线不是卡片；
 * 脉络是按状态分组的列表，上下游是底部面板（BriefFlow.tsx）；时间轴、两块明细的手机样子在 ProjectReport.tsx。 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { usePaneLocation, usePaneNavigate, usePaneRootRef } from './PaneContext';
import type { MemoryIndex, ReportResponse, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { useMemoryIndex, useTurns, useProjectFull, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { TopicBadge } from './RoleAvatar';
import { useTick } from './ui';
import { isRunningTurn, pref, setPref, topicHref } from './lib';
import { shortWhen } from './format';
import { etaText, firstParagraph, liveProgressNote } from './topicText';
import { ACT_CLS, ACT_WORD, briefOf, isDoing, phaseOf, type ActionView, type Brief } from './briefData';
import { named, oneBrief, plainPreview, waited, type LeadRow, type OneBrief, type RunRow, type YouRow } from './briefOne';
import './m/project-brief.css';
import { actionHint, hintOf, topicHint, type Focus } from './briefLinks';
import { FlowDrawer, FlowView, PhoneFlow, TChip } from './BriefFlow';
import { ownerQuote, withQuote } from './progressData';
import { ProjectTimeline } from './ProjectReport';
import { TIMELINE_ID } from './reportView';
import { useSay } from './Composer';
import { scrollBehavior } from './scrollMotion';
import { isMacPlatform } from './workTabs';
import './brief.css';
import './briefone.css';
import { StateIcon } from './StateIcon';

interface Go {
  /** 带着一句话去某个话题的输入框（去那个话题说） */
  topic: (t: SnapshotTopic, quote: string) => void;
  /** 带着一句话去负责人对话 */
  lead: (quote: string) => void;
}

const Since: React.FC<{ at: number; now: number; warn?: boolean }> = ({ at, now, warn }) =>
  at ? <span className={`bo-since${warn ? ' warn' : ''}`}>已等 {waited(now - at)}</span> : null;

/** 在你手上：每条两行——要你做什么、在哪；右边等了多久和一个直达的按钮 */
const YouRows: React.FC<{ rows: YouRow[]; now: number; live: boolean; go: Go; b: Brief }> = ({ rows, now, live, go, b }) => (
  <>
    {rows.map((r: YouRow) => {
      const quote: string = r.item ? ownerQuote(r.item) : r.topic ? `关于 T${r.topic.number}「${r.topic.title}」` : '';
      const why: string = r.item ? hintOf(b, [r.item.id]) : r.topic ? topicHint(b, r.topic.key) : '';
      return (
        <div key={r.key} className="bo-row you">
          <span className="bo-ic"><StateIcon k="owner" size={12} /></span>
          <span className="bo-txt"><b>{r.what}</b><small>{r.where}</small>{why ? <small className="bo-why">{why}</small> : null}</span>
          {live ? <Since at={r.since} now={now} warn /> : null}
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

const LeadRows: React.FC<{ rows: LeadRow[]; now: number; live: boolean; go: Go }> = ({ rows, now, live, go }) => (
  <>
    {rows.map((r: LeadRow) => (
      <div key={r.key} className="bo-row lead">
        <span className="bo-ic"><StateIcon k="check" size={12} /></span>
        <span className="bo-txt"><b>{r.what}</b>{r.where ? <small>{r.where}</small> : null}</span>
        {live && r.since ? <span className="bo-since">已等 {waited(now - r.since)}</span> : null}
        <span className="bo-btns"><button type="button" className="btn sm" onClick={() => go.lead(`请核对确认：${r.what}`)}>催负责人</button></span>
      </div>
    ))}
  </>
);

const RunRows: React.FC<{ rows: RunRow[]; now: number; live: boolean; b: Brief }> = ({ rows, now, live, b }) => (
  <>
    {rows.map(({ topic: t, slow }: RunRow) => {
      const p = t.progress;
      const total: number = p?.plan_total ?? t.running?.plan_total ?? 0;
      const done: number = p?.plan_total ? (p.plan_done ?? 0) : (t.running?.plan_done ?? 0);
      const note: string = liveProgressNote(p, now, live).text;
      const showSlow: boolean = live && slow;
      const start: number = t.running?.started_at ?? t.started_at ?? 0;
      const eta: string = etaText(p?.eta_seconds);
      const why: string = topicHint(b, t.key, true);
      return (
        <Link key={t.key} to={topicHref(t)} className={`bo-row run${showSlow ? ' slow' : ''}`}>
          <TopicBadge number={t.number} />
          <span className="bo-txt"><b>{t.title}</b><small>{total ? `第 ${Math.min(done + 1, total)}/${total} 步 · ` : ''}{[phaseOf(t) || (t.progress?.stopping ? '' : '在做'), note].filter(Boolean).join(' · ')}</small>{why ? <small className="bo-why">{why}</small> : null}</span>
          <span className="bo-time">{live && start ? <span>已做 {waited(now - start)}</span> : null}{eta ? <em>预计{eta}</em> : showSlow ? <em>这一步比平时慢</em> : null}</span>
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
      <span className="bo-chip"><StateIcon k={v.state} size={11} /> {ACT_WORD[v.state]}</span>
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

/** 手机简报的第一块：一句状态摘要（球在谁手上、等你 / 待核对 / 在做各几个，数只写这一次）、做完几个动作的进度条、跳到时间轴；
 *  下面紧跟着要你处理的行动卡（不再另起一块再写一遍“等你处理 1”，用户 12-06 看到首屏三次“等你 1”） */
const Summary: React.FC<{ o: OneBrief; b: Brief; onJump: () => void }> = ({ o, b, onJump }) => {
  const counts: string = [
    o.you.length ? `等你 ${o.you.length}` : '',
    o.lead.length ? `待核对 ${o.lead.length}` : '',
    o.run.length ? `在做 ${o.run.length}` : '',
  ].filter(Boolean).join(' · ');
  return (
    <header className={`bo-sum h-${o.hold}`}>
      <div className="bo-sum1">
        <i className="bo-sumdot" aria-hidden="true" />
        <b>{counts || o.holdWords}</b>
        <button type="button" className="bo-jump" onClick={onJump}>时间轴 ↓</button>
      </div>
      {b.actions.length ? (
        <div className="bo-sum2">
          <span>做完 {o.done.length}/{b.actions.length} 个动作</span>
          <span className="bo-bar" aria-hidden="true">{(['owner', 'check', 'doing', 'next', 'done'] as const).map((k) => (b.counts[k] ? <i key={k} className={`pb-s-${ACT_CLS[k]}`} style={{ flex: b.counts[k] }} /> : null))}</span>
        </div>
      ) : null}
    </header>
  );
};

const Block: React.FC<{ title: string; n: number; tone: string; empty: string; children?: React.ReactNode }> = ({ title, n, tone, empty, children }) => (
  <section className={`bo-blk ${tone}${n ? '' : ' empty'}`}>
    <h3>{title}<em>{n}</em>{!n ? <span className="bo-muted">{empty}</span> : null}</h3>
    {n ? children : null}
  </section>
);

/** 负责人小面板（电脑右栏）：状态、最近一句、直接发出的输入框（发出后在这里看它在想、它的回复）、规矩和资料 */
/** 右栏底部“记忆 N 条”：记忆页（v45）推了这个专项的条数就数在用的规矩、资料和决定，旧 Covey 数快照里专项带的规矩 */
const memoryCount = (p: Pick<SnapshotProject, 'key' | 'memory' | 'memory_count'>, idx: MemoryIndex | null | undefined): number => {
  const c = idx?.on ? idx.scopes.find((x) => x.key === `p:${p.key}`)?.counts : undefined;
  if (idx?.on) return c ? (c.rule || 0) + (c.note || 0) + (c.decision || 0) : 0;
  // 精简快照（compact=1）不带正文：先认服务端给的条数（K1b），没有再数数组
  return p.memory_count ?? p.memory?.length ?? 0;
};
/** 文件份数：同上，先认 library_count（K1b），没有再数（精简快照时由 useProjectFull 从详情补上） */
const libraryCount = (p: Pick<SnapshotProject, 'library' | 'library_count'>): number => p.library_count ?? p.library?.length ?? 0;

const LeadPanel: React.FC<{ lead: SnapshotTopic; p: SnapshotProject; base: string; now: number }> = ({ lead, p, base, now }) => {
  const mem: MemoryIndex | null | undefined = useMemoryIndex().data?.data;
  // 精简快照没有条数（K1b 还没上）时，从专项详情补的正文里数
  const full: SnapshotProject = useProjectFull(p).p;
  const [text, setText] = useState<string>('');
  const [sentAt, setSentAt] = useState<number>(0);
  const { data } = useTurns(lead.key);
  const say = useSay(lead.key);
  const turns: TurnView[] = data?.turns ?? [];
  const lastSeq: number = turns.reduce((m: number, t: TurnView) => Math.max(m, t.seq), 0);
  const reply: TurnView | undefined = [...turns].reverse().find((t: TurnView) => t.role === 'agent');
  const thinking: boolean = turns.some(isRunningTurn) || !!lead.running;
  const answered: boolean = !!reply && !!sentAt && (reply.ended_at ?? 0) >= sentAt && !thinking;
  const send = (): void => {
    if (!text.trim()) return;
    say(text, lastSeq);
    setText('');
    setSentAt(Math.floor(Date.now() / 1000));
  };
  const composing = useRef<boolean>(false);
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  // 最近一句是纯文本预览：回复里的 **加粗**、`代码`、标题和列表记号去掉（用户 11-29 看到一排星号）
  const words: string = plainPreview(reply?.body ? firstParagraph(reply.body) : lead.latest);
  return (
    <aside className="bo-rail">
      <h3>负责人<span className="bo-muted"> · {thinking ? '在想' : '空闲'}</span></h3>
      {sentAt && !answered ? <div className="bo-sent">已发出 · {thinking ? '负责人在想…' : '等负责人接手'}</div> : null}
      {words ? (
        <div className="bo-latest">
          <small>{answered ? '最新回复' : '最近一句'} · {shortWhen(reply?.ended_at ?? lead.updated_at, now)}</small>
          <p>{words}</p>
          <Link to={`${base}/chat`}>完整对话 ›</Link>
        </div>
      ) : <p className="bo-muted">负责人还没说过话</p>}
      <textarea
        className="bo-input"
        value={text}
        placeholder={mac ? '给负责人发消息…（⌘+Enter 发送）' : '给负责人发消息…（Ctrl+Enter 发送）'}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent) => {
          if (e.nativeEvent.isComposing || composing.current || e.keyCode === 229) return;
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            send();
          }
        }}
        rows={3}
      />
      <div className="bo-railfoot">
        {/* B3：拆成两个链接，记忆进「记忆」页签，文件去放资料库的右栏（电脑上在对话页右边，手机上是「规矩、资料和文件」那页） */}
        <span className="bo-railln">
          <Link to={`${base}/memory`} data-testid="brief-memory-link">记忆 {memoryCount(full, mem)} 条 ›</Link>
          <Link to={`${base}/chat`} data-testid="brief-files-link">文件 {libraryCount(full)} 份 ›</Link>
        </span>
        <button type="button" className="btn sm pri" disabled={!text.trim()} onClick={send}>发出</button>
      </div>
    </aside>
  );
};

export const ProjectBriefOne: React.FC<{ p: SnapshotProject; snap: SnapshotResponse; lead: SnapshotTopic | undefined; base: string; rep?: ReportResponse; topics: SnapshotTopic[] }> = ({ p, snap, lead, base, rep, topics }) => {
  const wide: boolean = useIsWide();
  const desktop: boolean = useIsDesktop();
  const live: boolean = useSnapshotLive();
  const now: number = useTick(30000);
  const nav = usePaneNavigate();
  const paneRoot = usePaneRootRef();
  const [doneOpen, setDoneOpen] = useState<boolean>(false);
  const [openLead, setOpenLead] = useState<boolean>(false);
  const [openRun, setOpenRun] = useState<boolean>(false);
  // 进展的两种看法：列表（默认，紧凑）、脉络（竖着按先后排），记住上次选的（所有专项一起）；点 T 号或条目打开上下游抽屉
  const [view, setViewRaw] = useState<'list' | 'flow'>(() => (pref('bo.view', 'list') === 'flow' ? 'flow' : 'list'));
  const setView = (v: 'list' | 'flow'): void => { setViewRaw(v); setPref('bo.view', v); };
  const [focus, setFocus] = useState<Focus | null>(null);
  const close = useCallback((): void => setFocus(null), []);
  const b: Brief = useMemo(() => briefOf(p, snap, now), [p, snap, now]);
  const o: OneBrief = useMemo(() => oneBrief(b, p, snap, now), [b, p, snap, now]);
  // 旧的 /report 链接跳回来时带着 #bo-timeline：在当前窗格内定位时间轴，避免多窗格撞 ID
  const loc = usePaneLocation();
  const jump = useCallback((smooth: boolean): void => {
    const scope: ParentNode = paneRoot.current ?? document;
    const el: HTMLElement | null = scope.querySelector<HTMLElement>(`#${TIMELINE_ID}`);
    el?.scrollIntoView({ behavior: smooth ? scrollBehavior() : 'auto', block: 'start' });
  }, [paneRoot]);
  useEffect(() => {
    if (loc.hash !== `#${TIMELINE_ID}`) return undefined;
    const id = window.setTimeout(() => jump(false), 60);
    return () => window.clearTimeout(id);
  }, [loc.hash, jump]);
  const go: Go = {
    topic: (t: SnapshotTopic, quote: string) => { setDraft(t.key, withQuote(quote, getDraft(t.key))); nav(topicHref(t)); },
    lead: (quote: string) => { if (lead) setDraft(lead.key, withQuote(quote, getDraft(lead.key))); nav(`${base}/chat`); },
  };
  const longestLead: number = live ? o.lead.reduce((m: number, r: LeadRow) => Math.max(m, r.since ? now - r.since : 0), 0) : 0;
  const slowN: number = live ? o.run.filter((r: RunRow) => r.slow).length : 0;
  // 手机：负责人手上、在跑各收成一行，点开再看（几个已经写在顶上的摘要里，这一行不再重复数）；电脑：有事就展开，两样都没有时压成一行
  const line = (title: string, hint: React.ReactNode, open: boolean, toggle: () => void, tone: string, body: React.ReactNode): React.ReactNode => (
    <section className={`bo-blk ${tone}${open ? '' : ' empty'}`}>
      <button type="button" className="bo-line" aria-expanded={open} onClick={toggle}><b>{title}</b>{hint}<i>{open ? '收起' : '›'}</i></button>
      {open ? body : null}
    </section>
  );
  // 在你手上、在负责人手上、在跑：是 0 就不画卡片（顶上那行已经写着数，用户 11-29：省出首屏），有事才画
  const middle: React.ReactNode = desktop ? (
    <>
      {o.lead.length ? <Block title="待负责人核对" n={o.lead.length} tone="lead" empty=""><LeadRows rows={o.lead} now={now} live={live} go={go} /></Block> : null}
      {o.run.length ? <Block title="在做" n={o.run.length} tone="run" empty=""><RunRows rows={o.run} now={now} live={live} b={b} /></Block> : null}
    </>
  ) : (
    <>
      {o.lead.length ? line('待负责人核对', <span className="bo-muted">{longestLead ? `最长等待 ${waited(longestLead)}` : ''}</span>, openLead, () => setOpenLead(!openLead), 'lead', <LeadRows rows={o.lead} now={now} live={live} go={go} />) : null}
      {o.run.length ? line('在做的话题', <span className={slowN ? 'bo-since warn' : 'bo-muted'}>{slowN ? `${slowN} 个比平时慢` : '正常'}</span>, openRun, () => setOpenRun(!openRun), 'run', <RunRows rows={o.run} now={now} live={live} b={b} />) : null}
    </>
  );
  return (
    <div className="bo-page">
      <div className="bo">
        <div className="bo-main">
          {desktop ? (
            <header className="bo-head">
              <span className={`bo-hold ${o.hold}`}>● {o.holdWords}</span>
              <span className="bo-goal">等你 {o.you.length} · 待核对 {o.lead.length} · 在做 {o.run.length}{b.actions.length ? ` · 做完 ${o.done.length}/${b.actions.length}` : ''}</span>
              <button type="button" className="bo-jump" onClick={() => jump(true)}>时间轴 ↓</button>
            </header>
          ) : <Summary o={o} b={b} onJump={() => jump(true)} />}
          {o.you.length ? (desktop
            ? <Block title="等你处理" n={o.you.length} tone="you" empty=""><YouRows rows={o.you} now={now} live={live} go={go} b={b} /></Block>
            : <section className="bo-you" aria-label="要你处理"><YouRows rows={o.you} now={now} live={live} go={go} b={b} /></section>) : null}
          {middle}
          <section className="bo-blk prog">
            <h3>进展{b.actions.length ? <em>{o.done.length}/{b.actions.length} 做完</em> : null}
              {b.actions.length ? <span className="bo-bar">{(['owner', 'check', 'doing', 'next', 'done'] as const).map((s) => (b.counts[s] ? <i key={s} className={`pb-s-${ACT_CLS[s]}`} style={{ flex: b.counts[s] }} /> : null))}</span> : null}
              {b.ctx.items.size ? (
                <span className="bo-view" role="tablist" aria-label="进展视图">
                  <button type="button" role="tab" aria-selected={view === 'list'} className={view === 'list' ? 'on' : ''} onClick={() => setView('list')}>列表</button>
                  <button type="button" role="tab" aria-selected={view === 'flow'} className={view === 'flow' ? 'on' : ''} onClick={() => setView('flow')}>脉络</button>
                </span>
              ) : null}
            </h3>
            {view === 'flow' ? (desktop
              ? <FlowView b={b} picked={focus && 'item' in focus ? focus.item : ''} onPick={setFocus} />
              : <PhoneFlow b={b} onPick={setFocus} />
            ) : (
              <>
                {!b.actions.length ? <div className="bo-muted">负责人还没把目标拆成动作{b.members.length ? `；专项里有 ${b.members.length} 个话题` : ''}</div> : null}
                {o.open.map((v: ActionView) => <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />)}
                {o.done.length ? <button type="button" className="bo-fold" onClick={() => setDoneOpen(!doneOpen)}>{doneOpen ? '收起做完的' : `做完 ${o.done.length} 个动作 ›`}</button> : null}
                {doneOpen ? o.done.map((v: ActionView) => <ActRow key={v.action.id} v={v} now={now} b={b} onPick={setFocus} />) : null}
                {b.actions.length && b.unmapped.length ? <div className="bo-muted bo-un">未关联目标的话题 {b.unmapped.length} 个</div> : null}
              </>
            )}
          </section>
          {/* 手机：和负责人说、规矩和文件的入口在进展下面、时间轴前面（不压在时间轴和两张明细最底下） */}
          {desktop && wide ? null : (
            <div className="bo-foot">
              <Link className="bo-say" to={`${base}/chat`}>{desktop ? '对负责人说一句…' : '和负责人说…'}</Link>
              {lead ? <Link className="bo-more" to={`${base}/rail`}>{desktop ? '规矩、资料和文件 ›' : '子话题与文件 ›'}</Link> : null}
            </div>
          )}
          {/* 复盘 · 时间轴在主栏里：电脑上滚到这里时右栏负责人面板还跟着 */}
          <ProjectTimeline p={p} topics={topics} lead={lead} rep={rep} now={now} />
        </div>
        {desktop && lead ? <LeadPanel lead={lead} p={p} base={base} now={now} /> : null}
      </div>
      {focus ? <FlowDrawer b={b} focus={focus} onPick={setFocus} onClose={close} sheet={!desktop} /> : null}
    </div>
  );
};

export default ProjectBriefOne;
