/* 大厅实验版「席位台」（T1086，docs/ui.md 13 节 U32）：顶上一行“上次看到之后”、要你定的收件箱，左边每位一组（管家、各专项负责人，
 * 话题挂在派它的人下面），右边只看选中那一位的对话（专项页负责人对话、管家只看自己的同一套 Conversation）。
 * 数据都是现有的快照和大厅轮次，算法在 roomLab.ts；开关在大厅页头，记在这台浏览器。 */
import React, { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ChevronLeft } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useRoomTurns, useSnapshot } from '@client/src/hooks/use-workbench';
import type { LaunchBox } from './launch';
import { Conversation } from './Conversation';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { buildRoom, leadName } from './room';
import { latestMark, loadMark, saveMark } from './unread';
import { hhmm } from './lib';
import { useTick } from './ui';
import { ageWords, catchUpOf, inboxOf, loadSeat, saveSeat, seatsOf, setRoomLab, type InboxItem, type Seat, type SeatTopic, type Tone } from './roomLab';
import './roomlab.css';

/** 管家那一位的阅读器：只看管家和不在专项里的话题 */
const BUTLER_ONLY = { butlerOnly: true };

/** 这一位自己的状态词：等你只在它自己问你时写（要你定）；成员话题在等你看后面的个数；安静不写 */
const WORD: Partial<Record<Tone, string>> = { stopped: '停住了', stuck: '可能卡住', running: '在做', queued: '排队' };

const topicHref = (key: string): string => `/topics/${encodeURIComponent(key)}`;

const TopicRow: React.FC<{ t: SeatTopic }> = ({ t }) => (
  <Link className="lab-trow" to={topicHref(t.key)}>
    <i className={`dot tone-${t.tone}`} />
    <TopicBadge number={t.number} />
    <span className="lab-tt">{t.title}</span>
    <span className="lab-tn">{t.note}</span>
  </Link>
);

const SeatGroup: React.FC<{ s: Seat; sel: boolean; onPick: () => void }> = ({ s, sel, onPick }) => {
  const [open, setOpen] = useState<boolean>(false);
  const chips: [Tone, string][] = [];
  if (s.counts.waiting) chips.push(['waiting', `等你 ${s.counts.waiting}`]);
  if (s.counts.stopped) chips.push(['stopped', `停住 ${s.counts.stopped}`]);
  if (s.counts.running) chips.push(['running', `在跑 ${s.counts.running}`]);
  if (s.counts.result) chips.push(['result', `有结果 ${s.counts.result}`]);
  const cls: string = ['lab-grp', sel ? 'sel' : '', s.dim ? 'dim' : '', s.tone === 'waiting' ? 'need' : ''].filter(Boolean).join(' ');
  return (
    <div className={cls} data-testid="lab-seat" data-seat={s.key}>
      <button type="button" className="lab-head" onClick={onPick} aria-pressed={sel}>
        <span className={`lab-av${s.tone === 'running' ? ' run' : ''}`}>
          <RoleAvatar name={s.kind === 'butler' ? 'butler' : s.avatar} size={s.dim ? 26 : 34} />
          {s.tone === 'waiting' ? <i className="lab-hand">!</i> : null}
        </span>
        <span className="lab-hbody">
          <span className="lab-l1">
            <b>{s.kind === 'lead' ? s.name : '管家'}</b>
            {s.ask ? <span className="lab-st tone-waiting">要你定</span> : WORD[s.tone] ? <span className={`lab-st tone-${s.tone}`}>{WORD[s.tone]}</span> : null}
            {chips.map(([tone, text]: [Tone, string]) => <span key={text} className={`lab-chip tone-${tone}`}>{text}</span>)}
          </span>
          {s.dim || !s.now ? null : <span className="lab-now">{s.now}</span>}
        </span>
      </button>
      {s.ask ? (
        <Link className="lab-bub" to={topicHref(s.key)}>
          <b>问你：</b><span className="lab-btxt">{s.ask.text}{s.ask.count > 1 ? `（共 ${s.ask.count} 题）` : ''}</span><span className="lab-go">去答 ›</span>
        </Link>
      ) : null}
      {s.dim ? null : s.topics.map((t: SeatTopic) => <TopicRow key={t.key} t={t} />)}
      {s.dim || !s.results.length ? null : open ? (
        s.results.map((t: SeatTopic) => <TopicRow key={t.key} t={t} />)
      ) : (
        <button type="button" className="lab-fold" onClick={() => setOpen(true)}>
          ▸ 有结果 {s.results.length}：{s.results.slice(0, 3).map((t: SeatTopic) => (t.number ? `T${t.number} ` : '') + t.title).join(' · ')}
        </button>
      )}
    </div>
  );
};

const Inbox: React.FC<{ items: InboxItem[] }> = ({ items }) => {
  const now: number = useTick(60000);
  if (!items.length) return null;
  return (
    <section className="lab-inbox" aria-label="要你定" data-testid="lab-inbox">
      <div className="lab-ih">
        <b>{items.length} 件要你定</b>
        <span className="t3">最久的等了 {ageWords(now - items[0].since)}</span>
      </div>
      {items.map((it: InboxItem) => (
        <div key={it.token} className="lab-ii">
          {it.kind === 'topic' ? <TopicBadge number={it.number} /> : <RoleAvatar name={it.kind === 'butler' ? 'butler' : it.avatar} size={20} />}
          <span className="lab-itxt"><b className="lab-iwho">{it.who}</b><span className="lab-iq">{it.text}{it.count > 1 ? `（共 ${it.count} 题）` : ''}</span></span>
          <span className="t3 lab-age">等了 {ageWords(now - it.since)}</span>
          {it.kind === 'butler' ? <span className="t3">去飞书答</span> : <Link className="btn pri sm" to={topicHref(it.topic)}>去答</Link>}
        </div>
      ))}
    </section>
  );
};

export const RoomLab: React.FC<{ butlerKey: string; launch: LaunchBox | null }> = ({ butlerKey, launch }) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const { data: snap } = useSnapshot();
  const rq = useRoomTurns(true);
  const seats: Seat[] = useMemo(() => seatsOf(snap, butlerKey), [snap, butlerKey]);
  const inbox: InboxItem[] = useMemo(() => inboxOf(snap, butlerKey), [snap, butlerKey]);
  // 已读位置只在原大厅往前推（实验版的阅读器不推，T1086）；这一行的「知道了」把它推到最新，摘要就收起
  const [seen, setSeen] = useState<number>(0);
  const rows = useMemo(() => (rq.data ? buildRoom({ turns: rq.data.turns, outbox: rq.data.outbox, snap, butler: butlerKey }) : []), [rq.data, snap, butlerKey]);
  const catchUp = useMemo(() => catchUpOf(rows, loadMark(), snap, butlerKey), [rows, snap, butlerKey, seen]);
  const markSeen = (): void => {
    const m = latestMark(rows);
    if (m) saveMark(m);
    setSeen((n: number) => n + 1);
  };
  const [picked, setPicked] = useState<string>(() => loadSeat());
  const [reading, setReading] = useState<boolean>(false);
  const sel: Seat | undefined = seats.find((s: Seat) => s.key === picked) ?? seats[0];
  const room = useMemo(() => (sel && sel.kind === 'lead' ? { lead: { key: sel.key, project: sel.project } } : BUTLER_ONLY), [sel?.key, sel?.kind, sel?.project]);
  const pick = (s: Seat): void => {
    setPicked(s.key);
    saveSeat(s.key);
    if (desktop) return;
    // 手机：负责人进专项页的对话（和点专项一样），管家在这一页打开只看管家的对话
    if (s.kind === 'lead') navigate(`/projects/${encodeURIComponent(s.project)}/chat`);
    else setReading(true);
  };
  const reader: React.ReactNode = !sel ? null : sel.kind === 'butler' ? (
    <Conversation key={`lab-${sel.key}`} topicKey={sel.key} mode="chat" who="管家" butler room={room} placeholder="发消息给管家，或输入 @ 提及成员、话题" launch={launch} />
  ) : (
    <Conversation
      key={`lab-${sel.key}`}
      topicKey={sel.key}
      mode="chat"
      who="负责人"
      room={room}
      head={<div className="lab-rhead"><b>{leadName(sel.name)}</b><Link className="t3" to={`/projects/${encodeURIComponent(sel.project)}`}>专项页 ›</Link></div>}
      placeholder="对负责人说…"
    />
  );
  if (!desktop && reading && sel) {
    return (
      <div className="lab lab-phone-read">
        <button type="button" className="lab-back" onClick={() => setReading(false)}><ChevronLeft />席位</button>
        {reader}
      </div>
    );
  }
  return (
    <div className={`lab${desktop ? '' : ' lab-phone'}`} data-testid="room-lab">
      {catchUp ? (
        <div className="lab-catch">
          <b>上次看到 {hhmm(catchUp.since)}</b>
          <span className="lab-ctxt">之后：{catchUp.parts.join(' · ')}</span>
          <button type="button" className="lab-link" onClick={markSeen}>知道了</button>
          <button type="button" className="lab-link" onClick={() => setRoomLab(false)}>看原大厅 ›</button>
        </div>
      ) : null}
      <Inbox items={inbox} />
      <div className="lab-main">
        <div className="lab-seats" role="list" aria-label="席位">
          {seats.map((s: Seat) => <SeatGroup key={s.key} s={s} sel={desktop && s.key === sel?.key} onPick={() => pick(s)} />)}
        </div>
        {desktop ? <div className="lab-reader">{reader}</div> : null}
      </div>
    </div>
  );
};

/** 大厅页头的切换：原大厅 / 实验版 */
export const LabSwitch: React.FC<{ on: boolean }> = ({ on }) => (
  <span className="tabs lab-switch" role="group" aria-label="大厅样式">
    <button type="button" className={on ? '' : 'on'} onClick={() => setRoomLab(false)} data-testid="room-lab-off">原大厅</button>
    <button type="button" className={on ? 'on' : ''} onClick={() => setRoomLab(true)} data-testid="room-lab-on">实验版</button>
  </span>
);
