import React, { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { AlertTriangle, Check, ChevronDown, Clock, Loader2 } from 'lucide-react';
import type { PlanItem, SnapshotProject, SnapshotTopic, StepView, TopicProgress, TurnFailure, TurnView } from '@shared/api.interface';
import { useSnapshot, useSnapshotLive, useTurns } from '@client/src/hooks/use-workbench';
import { DismissButton, RecoverActions, useBoardOn } from './RecoverBits';
import { DraftLines, LaterLine } from './LaterBits';
import { BgCommandList } from './BgCommandBits';
import { Dot, useTick } from './ui';
import { STOPPING_WORD } from './opWords';
import { toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  isOpenQuestion,
  isRunningTurn,
  isWaitingTurn,
  openQuestionKeys,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { fmtDur, shortWhen } from './format';
import { TopicMemory } from './MemoryPanel';
import { RAIL_TABS, RAIL_TAB_KEY, changes, deliverables, readTab, tabCount, type ChangeRow, type Deliverable, type FileVersion, type RailTab } from './railTabs';
import { MemoryList, useV43TopicEntries } from './MemoryList';
import { briefOf } from './memoryCenter';
import {
  FALLBACK_FAILURE, ago, askBand, etaText, firstParagraph, firstSentence, groupRounds, isHelperTurn, lastAgent, lastDoneAgent, liveProgressNote, splitTitle, topicGoal, type Round,
} from './topicText';
import { topicAllows } from './groups';
import { scrollBehavior } from './scrollMotion';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';

/** 一个话题此刻的进度：v4 的 progress 优先，没有就从 v3 的 plan / steps 和轮次里凑 */
interface ProgressView {
  topic: SnapshotTopic | undefined;
  progress: TopicProgress | undefined;
  plan: PlanItem[];
  done: number;
  total: number;
  live: TurnView | undefined;
  last: TurnView | undefined;
  failed: boolean;
  /** 这一轮在等你答题：没在跑，也没结束 */
  waiting: boolean;
  /** 停住的还在看板上（要你处理）；看板不列了就是“已停止”，灰着 */
  pressing: boolean;
  rounds: Round[];
  turns: TurnView[];
}

function useProgressView(topicKey: string): ProgressView {
  const { data } = useTurns(topicKey);
  const { data: snap } = useSnapshot();
  const qKeys: Set<string> = openQuestionKeys(snap);
  const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey) ?? (data?.topic as SnapshotTopic | undefined);
  const topicView = topic ? selectTopicView(topic, { qKeys }) : null;
  // v31：协助方答咨询的那几行不算这个话题自己的进度和结论（它自己的“有结果”和最近交付不变）
  const turns: TurnView[] = (data?.turns ?? []).filter((t: TurnView) => !isHelperTurn(t));
  const agents: TurnView[] = turns.filter((t: TurnView) => t.role !== 'owner' && t.role !== 'event');
  const live: TurnView | undefined = agents.find(isRunningTurn);
  const last: TurnView | undefined = lastAgent(turns);
  const withPlan: TurnView | undefined = live?.plan?.length ? live : [...agents].reverse().find((t: TurnView) => t.plan?.length);
  const plan: PlanItem[] = withPlan?.plan ?? [];
  const progress: TopicProgress | undefined = topic?.progress ?? (data?.topic as SnapshotTopic | undefined)?.progress;
  const total: number = progress?.plan_total ?? plan.length;
  const done: number = progress?.plan_total ? (progress.plan_done ?? 0) : plan.filter((p: PlanItem) => p.state === 'done').length;
  const failed: boolean = !live && isFailedTurn(last?.status);
  const waiting: boolean = !live && (isWaitingTurn(last?.status) || Boolean(topicView?.waiting));
  const pressing: boolean = !topic || selectStopPressing(topic);
  return { topic, progress, plan, done, total, live, last, failed, waiting, pressing, rounds: groupRounds(turns, topic?.round ?? 0), turns };
}

/** 进度条的样子：在跑的画当前一段，停住的画红，结束了的没做的一律灰 */
type SegState = 'live' | 'failed' | 'ended';
function segState(v: Pick<ProgressView, 'live' | 'failed' | 'pressing'>): SegState {
  return v.live ? 'live' : v.failed && v.pressing ? 'failed' : 'ended';
}

/** 右栏的大字：在跑、做满了写“步骤 5 / 8”；没做满就结束了要说清，免得以为还在跑 */
function stepsHeadline(v: Pick<ProgressView, 'live' | 'failed' | 'waiting' | 'pressing' | 'done' | 'total'>): string {
  if (v.live || v.waiting || v.done >= v.total) return `步骤 ${v.done} / ${v.total}`;
  if (v.failed) return `做到 ${v.done}/${v.total} 步${v.pressing ? '停住了' : '已停止'}`;
  return `做到 ${v.done}/${v.total} 步就结束了`;
}

/** 分段线：做完的绿；在跑的下一段蓝，停住的下一段红；已经结束的，没做的一律灰（T550 P1-3） */
export const SegBar: React.FC<{ done: number; total: number; state: SegState; className?: string }> = ({ done, total, state, className }) => {
  if (total <= 0) return null;
  const n: number = Math.min(total, 12);
  const on: number = Math.round((Math.min(done, total) / total) * n);
  const next: string = state === 'live' ? 'cur' : state === 'failed' ? 'cur fail' : '';
  return (
    <div className={`a-seg${className ? ` ${className}` : ''}`} role="img" aria-label={`步骤 ${done} / ${total}`}>
      {Array.from({ length: n }).map((_, i: number) => (
        <i key={i} className={i < on ? 'on' : i === on && done < total ? next : ''} />
      ))}
    </div>
  );
};

/** 话题页顶上的总览：目标、现在到哪、最新结论、等你的事（拿不到的那行不画）。
 * compact：用户往下滚时收成一行（状态 + 现在到哪），点开再展开 */
export const TopicOverview: React.FC<{ topicKey: string; mobile?: boolean; compact?: boolean; onExpand?: () => void }> = ({ topicKey, mobile, compact, onExpand }) => {
  const v: ProgressView = useProgressView(topicKey);
  const { data: snap } = useSnapshot();
  const { data } = useTurns(topicKey);
  const snapLive: boolean = useSnapshotLive();
  const now: number = useTick(30000);
  const board: boolean = useBoardOn();
  // 电脑外壳的页头右上角已经有“去回答”（U33）：总览卡不再放第二个（T1253，一屏一个重点）；手机页头没有，照旧放
  const headGo: boolean = useIsDesktop();
  const t: SnapshotTopic | undefined = v.topic;
  if (!t) return null;
  const qKeys: Set<string> = openQuestionKeys(snap);
  const tView = selectTopicView(t, { qKeys, live: snapLive });
  const p: TopicProgress | undefined = v.progress;
  // 目标用“本质”（对象 + 要达成的事，做完也不变）；要点与标题均为空时回退到首条用户提问，仍为空则不画目标行
  const goal: string = topicGoal(t, v.turns);
  const doneT: TurnView | undefined = lastDoneAgent(v.turns);
  const doneRound: Round | undefined = doneT ? v.rounds.find((r: Round) => r.agent === doneT) : undefined;
  const concl: string = doneT ? firstParagraph(doneT.body, 220) : '';
  // 轮次尚未返回前先回退快照里的待答问题，首帧即锁定结论带与按钮高度，避免轮次到达时顶动下方对话
  const snapAsk = snap?.questions.find((q) => q.topic_key === topicKey && isOpenQuestion(q)) ?? null;
  const question = data ? (data.question ?? null) : snapAsk;
  const lastRound: Round | undefined = v.rounds.filter((r: Round) => !r.event).slice(-1)[0];
  // 停住的还在看板上（要你处理）才是“等你的事”；看板不列了，就只说原因和能做什么（T550 P1-4）
  const pressing: boolean = v.pressing;

  const isNowHead: boolean = !question && !(v.failed && v.last) && !(concl && doneT);
  // 现在到哪
  let where: React.ReactNode = null;
  const stepPill: React.ReactNode = v.total > 0 ? <span className="a-step">步骤 {v.done}/{v.total}</span> : null;
  const eta: string = etaText(p?.eta_seconds);
  // 在等命令、这步比平均慢、可能卡住（仅 live 快照态计算时间类告警，boot 缓存态不亮假警报）
  const note = v.live ? liveProgressNote(p, now, snapLive) : { text: '', stuck: false };
  if (p?.phase || p?.last_activity || note.text) {
    const showPhase: boolean = !!p?.phase && !isNowHead;
    const hasSub: boolean = !!(stepPill || eta || p?.last_activity || note.text);
    if (showPhase || hasSub) {
      where = (
        <>
          {showPhase ? <b>{p?.phase}</b> : null}
          {hasSub ? (
            <span className="a-sub">
              {stepPill}
              {eta ? <span>预计{v.failed ? '继续后' : ''}{eta}</span> : null}
              {p?.last_activity ? (
                <span><Clock />{p.last_activity_at ? `${ago(p.last_activity_at, now)}：` : ''}{p.last_activity}</span>
              ) : null}
              {note.text ? <span className={note.stuck ? 'a-stuck' : 'a-slow'}>{note.text}</span> : null}
            </span>
          ) : null}
        </>
      );
    }
  } else if (v.live) {
    const doing: string = v.plan.find((x: PlanItem) => x.state === 'doing')?.title ?? '';
    const showDoing: boolean = !isNowHead || !!doing;
    if (showDoing || stepPill || v.live.started_at) {
      where = (
        <>
          {showDoing ? <b>{isNowHead ? doing : `在做第 ${lastRound?.n ?? t.round} 轮${doing ? `：${doing}` : ''}`}</b> : null}
          <span className="a-sub">
            {stepPill}
            {v.live.started_at ? <span><Clock />本轮 {fmtDur(now - v.live.started_at, false)}</span> : null}
          </span>
        </>
      );
    }
  } else if (v.failed) {
    const at: number | null = v.last?.ended_at ?? v.last?.started_at ?? null;
    where = (
      <>
        <b>第 {lastRound?.n ?? t.round} 轮{pressing ? '停住了' : '已停止'}</b>
        <span className="a-sub">
          {stepPill}
          {at ? <span><Clock />{shortWhen(at, now)}</span> : null}
        </span>
      </>
    );
  } else if (question || tView.waiting) {
    where = <b>等你</b>;
  } else if (v.last) {
    where = (
      <b className="a-plain">
        {tView.finished ? `第 ${lastRound?.n ?? t.round} 轮做完了` : `${tView.word} · 第 ${lastRound?.n ?? t.round} 轮`}
        <span className="a-mute"> · {shortWhen(v.last.ended_at ?? v.last.started_at, now)}</span>
      </b>
    );
  }

  if (compact) {
    const tn: ToneKey = v.failed && !tView.doing && !tView.stuck && !question ? (pressing ? 'stopped' : 'cancelled') : question ? 'waiting' : tView.tone;
    const line: string = (p?.stopping ? STOPPING_WORD : p?.phase)
      || (v.live ? `在做第 ${lastRound?.n ?? t.round} 轮` : v.failed ? `第 ${lastRound?.n ?? t.round} 轮${pressing ? '停住了' : '已停止'}：${splitTitle((v.last?.failure ?? FALLBACK_FAILURE).title)[0]}` : question || tView.waiting ? '等你' : concl ? `最新结论：${concl}` : '');
    return (
      <section className="a-ov a-ovc" aria-label="话题总览（已收起）">
        <button type="button" className="a-ovmini" onClick={onExpand} aria-expanded="false" title="展开总览">
          <Dot tone={tn} />
          <span className="a-ol">{toneWord(tn)}</span>
          <span className="a-om">{line}</span>
          {stepPill}
          <ChevronDown />
        </button>
      </section>
    );
  }

  // 等你的事
  let wait: React.ReactNode = null;
  if (question) {
    const first: string = question.questions[0]?.question ?? '';
    wait = (
      <>
        <span>{question.questions.length} 件：{first}{question.questions.length > 1 ? ` 等 ${question.questions.length} 题` : ''}</span>
        {topicAllows(t, 'answer') && !headGo ? (
          <button type="button" className="btn pri sm" onClick={() => document.getElementById('a-question')?.scrollIntoView({ block: 'start', behavior: scrollBehavior() })}>
            去回答
          </button>
        ) : null}
      </>
    );
  } else if (v.failed && v.last) {
    // 遵循 T1274 权限：不允许恢复（如已退群）时不渲染恢复按钮，只留「不管了」
    const f: TurnFailure = v.last.failure ?? FALLBACK_FAILURE;
    const dismissEl = pressing && board && t.kind === 'topic' && topicAllows(t, 'dismiss')
      ? <DismissButton topicKey={topicKey} className="btn sm a-ghost" />
      : null;
    wait = topicAllows(t, 'recover') ? (
      <RecoverActions
        className="a-wb"
        failure={f}
        topicKey={topicKey}
        jobId={v.last.job_id}
        canSwitch={t.kind === 'topic' && topicAllows(t, 'switch')}
        extra={dismissEl}
      />
    ) : dismissEl;
  }

  // 夜航 v2：顶部不再是三行表，而是一条结论带——一句大字（要你定的题、停住的原因或最新结论的第一句），
  // 两行补充，要你做的事带主按钮；“现在”收成带子底下一行；目标降成带子上方一行灰字。结论只在这里说一遍
  const nowTone: ToneKey = question ? 'waiting' : v.failed ? (pressing ? 'stopped' : 'cancelled') : tView.tone;
  let label: React.ReactNode;
  let head: string;
  let rest: string = '';
  if (question) {
    const band = askBand(question);
    label = <>{band.label}</>;
    head = band.head;
  } else if (v.failed && v.last) {
    const [h, r] = splitTitle((v.last.failure ?? FALLBACK_FAILURE).title);
    label = <>{pressing ? '停住了' : '已停止'} · 第 {lastRound?.n ?? t.round} 轮</>;
    head = h;
    rest = r;
  } else if (concl && doneT) {
    label = (
      <>最新结论{doneRound ? <> · <Link className="a-lnk" to={`?seq=${doneT.seq}`} replace>第 {doneRound.n} 轮 ›</Link></> : null}</>
    );
    head = firstSentence(concl, 80);
    rest = head.endsWith('…') ? '' : concl.slice(head.length).trim();
  } else {
    label = <>现在</>;
    head = p?.phase || (v.live ? `在做第 ${lastRound?.n ?? t.round} 轮` : goal || toneWord(nowTone));
  }
  return (
    <section className={`a-ov ov2${mobile ? ' m' : ''}`} aria-label="话题总览">
      {!mobile && goal ? <p className="ov2-goal" title={goal}><span>目标</span>{goal}</p> : null}
      <div className="ov2-band">
        <div className="ov2-l1">{label}</div>
        <h2 className="ov2-head">{head}</h2>
        {rest ? <p className="ov2-rest">{rest}</p> : null}
        {/* v61：网页上不能答的话题（群里的话题，ops 里没有 answer）不画「去回答」 */}
        {question ? (
          topicAllows(t, 'answer') && !headGo ? (
            <div className="ov2-act">
              <button type="button" className="btn pri sm" onClick={() => document.getElementById('a-question')?.scrollIntoView({ block: 'start', behavior: scrollBehavior() })}>去回答</button>
            </div>
          ) : null
        ) : wait && v.failed ? <div className="ov2-act">{wait}</div> : null}
        {t.revisit || t.owner_send?.length || t.bg_commands?.length ? (
          <div className="ov2-later">
            {t.revisit || t.bg_commands?.length ? <div className="ov2-later-head">在等什么</div> : null}
            <BgCommandList t={t} />
            <LaterLine t={t} />
            <DraftLines drafts={t.owner_send} />
          </div>
        ) : null}
        {where && !(question && !v.live) ? (
          <div className="ov2-now">
            <Dot tone={nowTone} />
            {isNowHead ? null : <span className="ov2-nowl">现在</span>}
            <span className="ov2-nowt">{where}</span>
          </div>
        ) : null}
      </div>
    </section>
  );
};

/** 手机：右栏变成总览下面的一条分段线（同步来自快照，避免异步记忆回填把对话整块顶下去导致首屏位移） */
export const MobileProgress: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const v: ProgressView = useProgressView(topicKey);
  if (v.total <= 0) return null;
  return <SegBar done={v.done} total={v.total} state={segState(v)} className="a-mprog" />;
};

/** 手机与窄屏的话题记忆块：放在对话流末尾渲染，异步加载完成时不会推动上方已绘制的消息产生布局位移 */
export const MobileTopicMemory: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const { data } = useTurns(topicKey);
  const [later, setLater] = useState<boolean>(false);
  useEffect(() => {
    const id: number = window.requestAnimationFrame(() => setLater(true));
    return () => window.cancelAnimationFrame(id);
  }, []);
  const v43 = useV43TopicEntries(topicKey, later);
  if (Array.isArray(v43)) {
    return briefOf(v43).total > 0 ? <div className="a-mobmem"><MemoryList entries={v43} scope="topics" /></div> : null;
  }
  return data?.memory?.length ? <div className="a-mobmem"><TopicMemory topicKey={topicKey} items={data.memory} /></div> : null;
};

/** 右栏只放进度：步骤清单、预计还要多久，加所在专项（“最近动静”和时间线重复，夜航 v2 去掉） */

/** 右栏的「交付物」：各轮的产物按文件归在一起，标第几版和时间；传到云空间的点了打开（U33） */
const FilesPanel: React.FC<{ files: Deliverable[] }> = ({ files }) =>
  files.length ? (
    <ul className="a-rfiles">
      {files.map((f: Deliverable) => {
        const v: FileVersion = f.versions[0];
        const ver: string = `v${f.versions.length} · 第 ${v.round} 轮${v.at ? ` · ${shortWhen(v.at)}` : ''}`;
        return (
          <li key={f.name}>
            {v.link ? <a href={v.link} target="_blank" rel="noreferrer"><b>{f.name}</b></a> : <b>{f.name}</b>}
            <span>{v.uploading ? `${ver} · 上传中` : v.error ? `${ver} · 没传上` : ver}</span>
            {f.versions.length > 1 ? (
              <span className="a-rolder">
                {f.versions.slice(1, 4).map((o: FileVersion, i: number) => (o.link
                  ? <a key={i} href={o.link} target="_blank" rel="noreferrer">v{f.versions.length - 1 - i}</a>
                  : <em key={i}>v{f.versions.length - 1 - i}</em>))}
              </span>
            ) : null}
          </li>
        );
      })}
    </ul>
  ) : <p className="a-note">这个话题还没有登记产物。</p>;

/** 右栏的「改动」：写了交付的那几轮（提交、部署、自检），新的在前（U33） */
const ChangesPanel: React.FC<{ rows: ChangeRow[] }> = ({ rows }) =>
  rows.length ? (
    <ul className="a-rfiles">
      {rows.map((r: ChangeRow) => (
        <li key={r.round}>
          <b>第 {r.round} 轮{r.at ? ` · ${shortWhen(r.at)}` : ''}</b>
          <span>{r.bits.join(' · ')}</span>
        </li>
      ))}
    </ul>
  ) : <p className="a-note">这个话题还没有提交或部署。</p>;

export const ProgressRail: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const v: ProgressView = useProgressView(topicKey);
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const { data } = useTurns(topicKey);
  const v43 = useV43TopicEntries(topicKey);
  const now: number = useTick(v.live ? 1000 : 30000);
  const t: SnapshotTopic | undefined = v.topic;
  const p: TopicProgress | undefined = v.progress;
  const project: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === t?.project_key);
  const eta: string = etaText(p?.eta_seconds);
  // 进度说明：可能卡住、在等命令、这步比平均慢只在 live 态计算，boot 缓存态不亮假警报
  const note = v.live ? liveProgressNote(p, now, snapLive) : { text: '', stuck: false };
  const stuck: boolean = note.stuck;
  const turns: TurnView[] = useMemo(() => data?.turns ?? [], [data?.turns]);
  const files: Deliverable[] = useMemo(() => deliverables(turns), [turns]);
  const changed: ChangeRow[] = useMemo(() => changes(turns), [turns]);
  // 页签写进链接（?rail=，T1253）：刷新、分享、卡片直达回到同一个页签；链接里没写时用这台浏览器上次看的
  const [params, setParams] = useSearchParams();
  const [saved, setSaved] = useState<RailTab>(() => {
    try { return readTab(window.localStorage.getItem(RAIL_TAB_KEY)); } catch { return 'progress'; }
  });
  const linked: string | null = params.get('rail');
  const tab: RailTab = linked ? readTab(linked) : saved;
  const pick = (k: RailTab): void => {
    setSaved(k);
    try { window.localStorage.setItem(RAIL_TAB_KEY, k); } catch { /* 存不了就只记在这一页 */ }
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('rail', k);
    setParams(next, { replace: true });
  };
  return (
    <aside className="a-rail" aria-label="进度">
      <div className="a-rtabs" role="tablist" aria-label="右栏">
        {RAIL_TABS.map((x) => {
          const n: string = tabCount(x.key, files.length, changed.length);
          return (
            <button key={x.key} type="button" role="tab" aria-selected={tab === x.key} className={tab === x.key ? 'on' : ''} onClick={() => pick(x.key)}>
              {x.label}{n ? <i>{n}</i> : null}
            </button>
          );
        })}
      </div>
      {tab === 'files' ? <FilesPanel files={files} /> : tab === 'changes' ? <ChangesPanel rows={changed} /> : (
      <>
      {v.total > 0 ? (
        <>
          <div className="a-rbig">
            <b>{stepsHeadline(v)}</b>
            {eta ? <span>预计{v.failed ? '继续后' : ''}{eta}</span> : v.live?.started_at ? <span>本轮已跑 {fmtDur(now - v.live.started_at, false)}</span> : null}
          </div>
          <SegBar done={v.done} total={v.total} state={segState(v)} />
        </>
      ) : (
        <div className="a-rbig">
          {/* 停住的跟看板走：点过不管了、看板不列了是灰的已停止，和页头、结论带一个说法 */}
          {/* 在做时不再写“在做”两个字（页头胶囊和输入框上沿的运行胶囊已经说了，T1253）：大字写这一轮跑了多久 */}
          <b>{v.live ? (v.live.started_at ? `本轮已跑 ${fmtDur(now - v.live.started_at, false)}` : '刚开始') : t ? selectTopicView(t, { qKeys: openQuestionKeys(snap), live: snapLive }).word : ''}</b>
          {!v.live && eta ? <span>预计{eta}</span> : null}
        </div>
      )}
      {note.text ? <p className={note.stuck ? 'a-stuck' : 'a-slow'}>{note.text}</p> : null}
      {v.plan.length ? (
        <ol className="a-steps">
          {v.plan.map((s: PlanItem, i: number) => {
            const cur: boolean = s.state === 'doing';
            const fail: boolean = cur && v.failed;
            return (
              <li key={i} className={`a-st ${s.state === 'done' ? 'done' : fail ? 'fail' : cur ? 'cur' : 'todo'}`}>
                <span className="a-smk">
                  {s.state === 'done' ? <Check /> : fail ? <AlertTriangle /> : cur ? <Loader2 className="spin" /> : <i className="a-hole" />}
                </span>
                <span className="a-sn">
                  {s.title}
                  {fail ? <em>出错，待继续</em> : cur ? <em>{stuck ? '可能卡住' : '在做'}</em> : null}
                </span>
              </li>
            );
          })}
        </ol>
      ) : null}
      {project ? (
        <>
          <h3>所在专项</h3>
          <Link className="a-rproj" to={`/projects/${encodeURIComponent(project.key)}`}>
            <b>{project.title}</b>
            <span>
              {project.counts.topics} 个话题
              {project.counts.waiting ? ` · ${project.counts.waiting} 等你` : ''}
              {project.counts.running ? ` · ${project.counts.running} 在做` : ''}
            </span>
          </Link>
        </>
      ) : null}
      {!v.total && !project ? <p className="a-note">这个话题还没有进度数据。</p> : null}
      {Array.isArray(v43) ? (v43.length ? <MemoryList entries={v43} scope="topics" /> : null) : <TopicMemory topicKey={topicKey} items={data?.memory} />}
      </>
      )}
    </aside>
  );
};
