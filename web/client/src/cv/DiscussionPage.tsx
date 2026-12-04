/** 讨论组页（/discussions/<id>，数据约定 v66）：顶栏是组名、成员头像（牵头人带冠）、状态和「管理」；中间是一条时间线（你、群里的人、成员的回复、
 *  Bridge 的提示按时间排），你说的那句下面是认领标签和「改派」；接力在走时有一条进度和「停止接力」；底部输入框能 @ 本组成员（按点的顺序依次接手，
 *  最多 4 位）、引用一条消息、带附件，不 @ 就按认领定由谁接。回执 done 之后讨论组的数据会再取一次（opTrack.pullPlan）。 */
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Bot, CornerUpLeft, Play, Quote as QuoteIcon, Settings2, X } from 'lucide-react';
import type { DiscussionLine, DiscussionMember, DiscussionSummary, DiscussionView, SayFile } from '@shared/api.interface';
import { newOpId, useDiscussion, useDiscussions, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { Composer, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import type { Trigger } from './RichText';
import { Head } from './Shell';
import { Md } from './Md';
import { Dot } from './ui';
import { shortWhen } from './format';
import { opWords } from './opWords';
import { sendOp, useOutboxOp, type OpResult } from './sendOp';
import { canDo } from './webOps';
import { dropMention, participants, plainMentions, type MentionAttrs } from './mention';
import { clearMentionEnv, setMentionEnv } from './mentionEnv';
import type { MentionInfo } from './collab';
import { AskHint, BatonBar, ClaimChip, DiscussionDialog, FaceRow, MemberFace } from './DiscussionBits';
import {
  chainSizes, discussionsOn, isDiscussionId, legWords, liveChain, memberAsks, memberPicks, mentionBlocked, MENTION_MAX, namer, quoteWords, roundWords, sayPayload,
  searchMembers, stateOf,
} from './discussionView';
import './discussion.css';

/** 刚发出去、时间线里还没出现的一句 */
interface Pending {
  id: string;
  text: string;
  at: number;
  phase: 'sending' | 'waiting' | 'done' | 'failed' | 'unsent' | 'timeout';
  message: string;
}

/** 时间线里出现了同样的话（你说的、发出之后的），就不再画那条“刚发出” */
const landed = (p: Pending, lines: readonly DiscussionLine[]): boolean => {
  const head: string = p.text.trim().slice(0, 24);
  return lines.some((l: DiscussionLine) => l.speaker === 'owner' && l.at >= p.at / 1000 - 30 && (!head || l.text.trim().startsWith(head)));
};

/** 一行：你、群里的人、成员、Bridge 的提示 */
const Line: React.FC<{
  l: DiscussionLine;
  members: readonly DiscussionMember[];
  name: (key: string) => string;
  id: string;
  canReassign: boolean;
  onQuote: (l: DiscussionLine) => void;
  sizes: ReadonlyMap<string, number>;
}> = ({ l, members, name, id, canReassign, onQuote, sizes }) => {
  if (l.speaker === 'bot') {
    return (
      <div className="dz-bot" data-seq={l.seq} data-testid="line-bot">
        <Bot aria-hidden="true" />
        <span>{l.text}</span>
        <span className="t3 dz-tm">{shortWhen(l.at)}</span>
      </div>
    );
  }
  const m: DiscussionMember | undefined = l.speaker === 'member' ? members.find((x: DiscussionMember) => x.key === l.who) : undefined;
  const who: string = l.speaker === 'owner' ? '你' : l.name || (m?.name ?? '成员');
  const leg: string = legWords(l.leg, l.leg ? sizes.get(l.leg.chain) : undefined);
  return (
    <div className={`dz-line ${l.speaker}`} data-seq={l.seq} data-message={l.message_id} data-testid={`line-${l.speaker}`}>
      <span className="dz-lav">
        {l.speaker === 'member' ? <MemberFace m={{ kind: l.who === 'butler' ? 'butler' : 'lead', avatar: l.avatar || m?.avatar || '', name: who }} size={28} />
          : <span className={`dz-me${l.speaker === 'person' ? ' person' : ''}`} aria-hidden="true">{l.speaker === 'owner' ? '你' : Array.from(who)[0]}</span>}
      </span>
      <div className="dz-lb">
        <div className="dz-lh">
          <b>{who}</b>
          {l.speaker === 'member' && m?.project && m.project !== who ? <span className="t3 dz-lp">专项「{m.project}」</span> : null}
          {leg ? <span className="dz-leg">{leg}</span> : null}
          <span className="t3 dz-tm">{shortWhen(l.at)}</span>
          <span className="sp" />
          <button type="button" className="dz-act" onClick={() => onQuote(l)} title="引用这条回复" aria-label="引用" data-testid="line-quote"><CornerUpLeft /><span className="dz-actw">引用</span></button>
        </div>
        <div className="dz-lt"><Md body={l.text} dim={false} /></div>
        {l.claim ? (
          <div className="dz-lc">
            <ClaimChip claim={l.claim} members={members} name={name} discussion={id} canReassign={canReassign} />
          </div>
        ) : null}
      </div>
    </div>
  );
};

/** 刚发出去的一句：发送中、等 Covey、Covey 的回执（交给了谁、在判断由谁接、讨论组暂停着…） */
const PendingLine: React.FC<{ p: Pending; onDrop: () => void }> = ({ p, onDrop }) => {
  const bad: boolean = p.phase === 'failed' || p.phase === 'unsent';
  return (
    <div className="dz-line owner pending" data-testid="line-pending">
      <span className="dz-lav"><span className="dz-me" aria-hidden="true">你</span></span>
      <div className="dz-lb">
        <div className="dz-lh"><b>你</b><span className="t3 dz-tm">{shortWhen(p.at / 1000)}</span></div>
        <div className="dz-lt"><Md body={p.text} dim={false} /></div>
        <div className={`dz-receipt${bad ? ' bad' : p.phase === 'done' ? ' ok' : ''}`} role={bad ? 'alert' : 'status'}>
          {p.phase === 'unsent' ? `没发出去：${p.message}` : opWords(p.phase, p.message)}
          {bad ? <button type="button" className="dz-act" onClick={onDrop}>知道了</button> : null}
        </div>
      </div>
    </div>
  );
};

/** 输入框上沿：@ 候选、引用条 */
const Top: React.FC<{
  found: DiscussionMember[] | null;
  active: number;
  onPick: (m: DiscussionMember) => void;
  quote: { message_id: string; words: string } | null;
  onClearQuote: () => void;
}> = ({ found, active, onPick, quote, onClearQuote }) => (
  <div className="rm-top">
    {found ? (
      <div className="rm-picks" role="listbox" aria-label="@ 谁" data-testid="mention-list">
        {found.length ? found.map((m: DiscussionMember, i: number) => (
          <button
            type="button"
            role="option"
            aria-selected={i === active}
            key={m.key}
            className={`rm-pick${i === active ? ' on' : ''}`}
            data-key={m.key}
            onMouseDown={(e: React.MouseEvent) => {
              e.preventDefault();
              onPick(m);
            }}
          >
            <MemberFace m={m} size={18} />
            <span>{m.name}</span>
            <span className="rm-ptitle t3">{m.scope}</span>
          </button>
        )) : <span className="t3 rm-none">讨论组里没有这位成员</span>}
      </div>
    ) : null}
    {quote ? (
      <div className="rm-quote" data-testid="room-quote">
        <QuoteIcon />
        <span className="rm-qwho">引用</span>
        <span className="rm-qtx">{quote.words}</span>
        <button type="button" className="rm-x" onClick={onClearQuote} aria-label="取消引用" title="取消引用"><X /></button>
      </div>
    ) : null}
  </div>
);

/** 讨论组的输入框：@ 成员（按第一次插入的先后，最多 4 位）、引用、附件；发 discuss_say */
function useGroupComposer(d: DiscussionSummary, input: React.RefObject<ComposerHandle>, onSent: (p: Pending) => void, onResult: (id: string, patch: Partial<Pending>) => void) {
  const qc = useQueryClient();
  const draftKey: string = `discussion:${d.id}`;
  const members: DiscussionMember[] = d.members;
  const [picks, setPicks] = useState<string[]>(() => memberPicks(participants([], getDraft(draftKey)), members));
  const picksRef = useRef<string[]>(picks);
  picksRef.current = picks;
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [active, setActive] = useState<number>(0);
  const [quote, setQuote] = useState<{ message_id: string; words: string } | null>(null);
  const found: DiscussionMember[] | null = trigger ? searchMembers(members, trigger.query, picks) : null;
  const onText = (v: string): void => {
    const next: string[] = memberPicks(participants(picksRef.current, v), members);
    if (next.length !== picksRef.current.length || next.some((k: string, i: number) => k !== picksRef.current[i])) {
      picksRef.current = next;
      setPicks(next);
    }
  };
  const attrsOf = (m: DiscussionMember): MentionAttrs => ({ key: m.key, kind: m.kind, label: m.name, ...(m.avatar ? { avatar: m.avatar } : {}), number: null });
  const pick = (m: DiscussionMember): void => {
    input.current?.mention(attrsOf(m), trigger ?? undefined);
    setTrigger(null);
    setActive(0);
    window.requestAnimationFrame(() => input.current?.focus());
  };
  const drop = (key: string): void => {
    const v: string = dropMention(getDraft(draftKey), key);
    setDraft(draftKey, v);
    onText(v);
  };
  // 输入框里胶囊的样子（头像、名字）和胶囊菜单的“移出”
  const info = useMemo(() => new Map<string, MentionInfo>(members.map((m: DiscussionMember) => [m.key, {
    key: m.key, kind: m.kind, label: m.name, ...(m.avatar && m.kind === 'lead' ? { avatar: m.avatar } : {}),
  }])), [members]);
  useEffect(() => {
    setMentionEnv({ info, summarizer: null, canSet: false, setIntegrator: () => undefined, remove: drop });
  });
  useEffect(() => () => clearMentionEnv(), []);
  const blocked: string = mentionBlocked(picks);
  const send = (raw: string, files: SayFile[]): boolean => {
    const text: string = plainMentions(raw).trim();
    const order: string[] = memberPicks(picksRef.current, members);
    if (mentionBlocked(order)) {
      toast.error(mentionBlocked(order));
      return false;
    }
    if (!text && !files.length) return false;
    const id: string = newOpId();
    const body = sayPayload(d.id, text, order, quote?.message_id ?? null, files);
    onSent({ id, text: text || files.map((f: SayFile) => f.name).join('、'), at: Date.now(), phase: 'sending', message: '' });
    void sendOp({ op_id: id, kind: 'discuss_say', payload: { ...body } }, qc, () => onResult(id, { phase: 'waiting' })).then((r: OpResult) => onResult(id, { phase: r.phase, message: r.message }));
    setQuote(null);
    setPicks([]);
    picksRef.current = [];
    setTrigger(null);
    return true;
  };
  const keys = (e: KeyLike): boolean => {
    if (!found) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      setTrigger(null);
      return true;
    }
    if (!found.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.metaKey && !e.ctrlKey) || e.key === 'Tab') {
      e.preventDefault();
      pick(found[Math.min(active, found.length - 1)]);
      return true;
    }
    return false;
  };
  const name = (k: string): string => members.find((m: DiscussionMember) => m.key === k)?.name ?? k;
  const chip: React.ReactNode = picks.length ? (
    <span className={`rc${blocked ? ' bad' : ' rc-baton'}`} title={blocked || `按点的顺序：${picks.map(name).join(' → ')}`} data-testid="discussion-order">
      {blocked || <>依次接手 {picks.map((k: string, i: number) => <React.Fragment key={k}>{i ? <span className="rc-arrow" aria-hidden="true">→</span> : null}{name(k)}</React.Fragment>)}</>}
    </span>
  ) : <span className="rc rc-baton t3" data-testid="discussion-order">不 @：按认领定由谁接</span>;
  const route: ComposerRoute = {
    top: <Top found={found} active={Math.min(active, Math.max(0, (found?.length ?? 1) - 1))} onPick={pick} quote={quote} onClearQuote={() => setQuote(null)} />,
    chip,
    title: picks.length ? `按点的顺序依次接手：${picks.map(name).join(' → ')}` : '不 @ 也能发：先按规则，再问认领路由，拿不准交给牵头人',
    keys,
    send,
    onTrigger: (t: Trigger | null) => {
      setTrigger(t);
      if (t) setActive(0);
    },
    ...(blocked ? { blocked } : {}),
  };
  const putQuote = (l: DiscussionLine): void => {
    setQuote({ message_id: l.message_id, words: quoteWords(l) });
    window.requestAnimationFrame(() => input.current?.focus());
  };
  return { route, onText, putQuote, draftKey };
}

/** 时间线滚到底：新的一行来了、你自己在底下附近时跟着到底（往上翻着看时不打扰） */
function useStick(dep: number): React.RefObject<HTMLDivElement> {
  const box = useRef<HTMLDivElement>(null);
  const near = useRef<boolean>(true);
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    const on = (): void => {
      near.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
    };
    el.addEventListener('scroll', on, { passive: true });
    return () => el.removeEventListener('scroll', on);
  }, []);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (el && near.current) el.scrollTop = el.scrollHeight;
  }, [dep]);
  return box;
}

const Body: React.FC<{ d: DiscussionSummary; v: DiscussionView }> = ({ d, v }) => {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  const { data: snap } = useSnapshot();
  const input = useRef<ComposerHandle>(null);
  const [pending, setPending] = useState<Pending[]>([]);
  const name = useMemo(() => namer(d.members), [d.members]);
  const { route, onText, putQuote, draftKey } = useGroupComposer(
    d, input,
    (p: Pending) => setPending((cur: Pending[]) => [...cur, p]),
    (id: string, patch: Partial<Pending>) => setPending((cur: Pending[]) => cur.map((p: Pending) => (p.id === id ? { ...p, ...patch } : p))),
  );
  const lines: DiscussionLine[] = v.timeline;
  // 时间线里已经有了的就不再画“刚发出”；办好了的回执留着，直到它出现在时间线里
  const shown: Pending[] = pending.filter((p: Pending) => !(p.phase !== 'failed' && p.phase !== 'unsent' && landed(p, lines)));
  useEffect(() => {
    if (shown.length !== pending.length) setPending(shown);
  }, [shown, pending.length]);
  const box = useStick(lines.length + shown.length);
  const chain = liveChain(v);
  const sizes = useMemo(() => chainSizes(v.chains), [v.chains]);
  const paused: string = roundWords(v, name);
  const canReassign: boolean = canDo(ops, 'discuss_reassign') && d.members.length > 1;
  const resume = useOutboxOp();
  return (
    <>
      <AskHint asks={memberAsks(d.members, snap)} />
      {d.state === 'stopped' ? (
        <div className="dz-note" role="status" data-testid="discussion-paused">
          <span><b>讨论组暂停着</b>：成员不接话，你说的话照样记下</span>
          <span className="sp" />
          {resume.line && resume.phase !== 'done' ? <span className="t3">{resume.line}</span> : null}
          {canDo(ops, 'discuss_update') ? (
            <button type="button" className="btn sm" disabled={resume.busy} onClick={() => void resume.run({ op_id: newOpId(), kind: 'discuss_update', payload: { discussion: d.id, state: 'active' } })}>
              <Play aria-hidden="true" />恢复
            </button>
          ) : null}
        </div>
      ) : null}
      <div className="dz-scroll" ref={box} data-testid="discussion-timeline">
        <div className="dz-in">
          {v.omitted ? <div className="dz-omit" data-testid="timeline-omitted">更早的 {v.omitted} 条没显示：这里只留最新的 {lines.length} 条</div> : null}
          {!lines.length && !shown.length ? (
            <div className="nb-empty dz-empty">
              <b>还没有人说话</b>
              <span>在下面说一句：不 @ 时按各位的职责认领由谁接，@ 几位就按点的顺序依次接手。</span>
            </div>
          ) : null}
          {lines.map((l: DiscussionLine) => (
            <Line key={`${l.seq}-${l.message_id}`} l={l} members={d.members} name={name} id={d.id} canReassign={canReassign} onQuote={putQuote} sizes={sizes} />
          ))}
          {shown.map((p: Pending) => (
            <PendingLine key={p.id} p={p} onDrop={() => setPending((cur: Pending[]) => cur.filter((x: Pending) => x.id !== p.id))} />
          ))}
        </div>
      </div>
      <div className="dz-foot">
        {chain ? (
          <BatonBar
            chain={chain}
            name={name}
            face={(k: string) => <MemberFace m={d.members.find((m: DiscussionMember) => m.key === k)} size={16} />}
            stop={canDo(ops, 'discuss_stop') ? { discussion: d.id } : null}
          />
        ) : null}
        {paused && !chain ? <div className="dz-note warn" role="status" data-testid="round-paused"><span>{paused}</span></div> : null}
        <Composer
          key={draftKey}
          topicKey={draftKey}
          maxSeq={0}
          inputRef={input}
          onValue={onText}
          route={canDo(ops, 'discuss_say') ? route : null}
          placeholder={`说一句；输入 @ 点本组成员，最多 ${MENTION_MAX} 位依次接手`}
        />
      </div>
    </>
  );
};

const DiscussionPage: React.FC = () => {
  const { id = '' } = useParams();
  const settings = useSettings();
  const s = settings.data?.data;
  const on: boolean = discussionsOn(s?.discussions, s?.ops);
  const list = useDiscussions(on);
  const view = useDiscussion(id, on && isDiscussionId(id));
  const [managing, setManaging] = useState<boolean>(false);
  if (!isDiscussionId(id)) return <Navigate to="/" replace />;
  if (!settings.data) {
    return <div className="pg-wait" aria-busy="true" aria-label="载入中"><div className="pg-wait-h" /><div className="pg-wait-b" /></div>;
  }
  if (!on) {
    return (
      <div className="dz-page">
        <Head title="讨论组" />
        <div className="nb-empty">
          <b>讨论组没有开</b>
          <span>讨论组默认关着。在服务的环境变量里设 COVEY_DISCUSSIONS=1、重启服务后，侧栏会多出「讨论组」一节。</span>
        </div>
      </div>
    );
  }
  const v: DiscussionView | undefined = view.data?.data;
  const d: DiscussionSummary | undefined = list.data?.data.items.find((x: DiscussionSummary) => x.id === id) ?? v?.discussion;
  if (!d || !v) {
    const loading: boolean = view.isLoading || list.isLoading;
    return (
      <div className="dz-page">
        <Head title="讨论组" />
        {loading ? (
          <div className="pg-wait" aria-busy="true" aria-label="载入中"><div className="pg-wait-h" /><div className="pg-wait-b" /></div>
        ) : (
          <div className="nb-empty">
            <b>找不到这个讨论组</b>
            <span>它可能已经删掉了，或者还没同步过来。从侧栏「讨论组」里另选一个，或者新建一个。</span>
            <Link to="/butler" className="btn sm">去大厅</Link>
          </div>
        )}
      </div>
    );
  }
  const st = stateOf(d);
  const host: DiscussionMember | undefined = d.members.find((m: DiscussionMember) => m.key === d.host);
  const canManage: boolean = canDo(s?.ops, 'discuss_update');
  return (
    <div className="dz-page" data-testid="discussion-page">
      <Head
        title={d.title}
        back="/butler"
        badge={<span className={`dz-state tone-${st.tone}`} data-testid="discussion-state">{st.tone !== 'idle' ? <Dot tone={st.tone} /> : null}{st.word}</span>}
        sub={<>{d.members.length} 位成员{host ? ` · 牵头人 ${host.name}` : ''}</>}
        right={(
          <>
            <FaceRow members={d.members} host={d.host} />
            {canManage ? (
              <button type="button" className="btn sm" onClick={() => setManaging(true)} data-testid="discussion-manage-open" title="改成员、组名、牵头人，暂停或删除">
                <Settings2 aria-hidden="true" />管理
              </button>
            ) : null}
          </>
        )}
      />
      <Body key={d.id} d={d} v={v} />
      {managing ? <DiscussionDialog data={list.data?.data} d={d} onClose={() => setManaging(false)} /> : null}
    </div>
  );
};
export default DiscussionPage;
