/** 讨论组的零件（数据约定 v66）：成员头像、认领标签和改派、接力进度和停止、新建与管理讨论组的弹层。
 *  讨论组页、侧栏、大厅共用；算法都在 discussionView.ts（纯函数）。 */
import React, { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { ArrowRightLeft, Check, ChevronDown, Crown, Pause, Pin, Play, Square, Trash2 } from 'lucide-react';
import type { BatonChain, DiscussionClaim, DiscussionMember, DiscussionsData, DiscussionSummary, DiscussionsResponse } from '@shared/api.interface';
import { DISCUSSIONS_KEY, newOpId, useSnapshot } from '@client/src/hooks/use-workbench';
import { RoleAvatar } from './RoleAvatar';
import { StepCells } from './ui';
import { Dialog, Field, charCount } from './Dialog';
import { opWords } from './opWords';
import { useOutboxOp, type OpResult } from './sendOp';
import {
  chainProgress, claimTag, createdOne, discussionTo, groupError, memberAsks, previousLines, reassignChoices, titleOf, toggleMember, updatePayload,
  type ClaimTag, type GroupForm, type MemberAsk,
} from './discussionView';
import './discussion.css';

/** 成员的头像：管家是管家那张图，负责人是它的头像（资料里选的或按专项挑的） */
export const MemberFace: React.FC<{ m: Pick<DiscussionMember, 'avatar' | 'kind' | 'name'> | undefined; size?: number }> = ({ m, size = 20 }) => (
  <span className="dz-face" title={m?.name}>
    <RoleAvatar name={m?.kind === 'butler' ? 'butler' : m?.avatar} size={size} />
  </span>
);

/** 一排成员头像，牵头人带一个小冠；名字放 title 里 */
export const FaceRow: React.FC<{ members: readonly DiscussionMember[]; host: string; max?: number; size?: number }> = ({ members, host, max = 6, size = 20 }) => (
  <span className="dz-faces" aria-label={`成员：${members.map((m: DiscussionMember) => `${m.name}${m.key === host ? '（牵头人）' : ''}`).join('、')}`}>
    {members.slice(0, max).map((m: DiscussionMember) => (
      <span key={m.key} className={`dz-fw${m.key === host ? ' host' : ''}`} title={`${m.name}${m.key === host ? ' · 牵头人' : ''}${m.project && m.project !== m.name ? ` · 专项「${m.project}」` : ''}`}>
        <MemberFace m={m} size={size} />
        {m.key === host ? <Crown className="dz-crown" aria-hidden="true" /> : null}
      </span>
    ))}
    {members.length > max ? <span className="dz-more">+{members.length - max}</span> : null}
  </span>
);

/** 点开别处、按 Esc 收起 */
function useAway(open: boolean, close: () => void): React.RefObject<HTMLSpanElement> {
  const box = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent): void => {
      if (!box.current?.contains(e.target as Node)) close();
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open, close]);
  return box;
}

/**
 * 你说的那句下面的认领标签：“规则 → A”“认领路由 · 把握 82% → A”“牵头人兜底 → A”“已改派 → B”。
 * 点开看原因、改派之前的几次决定，和「改派」（选一位成员，discuss_reassign）。
 */
export const ClaimChip: React.FC<{
  claim: DiscussionClaim;
  members: readonly DiscussionMember[];
  name: (key: string) => string;
  discussion: string;
  canReassign: boolean;
}> = ({ claim, members, name, discussion, canReassign }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [picking, setPicking] = useState<boolean>(false);
  const close = React.useCallback(() => {
    setOpen(false);
    setPicking(false);
  }, []);
  const box = useAway(open, close);
  const op = useOutboxOp();
  const tag: ClaimTag = claimTag(claim, name);
  const before: string[] = previousLines(claim, name);
  const choices: DiscussionMember[] = reassignChoices(claim, members);
  const reassign = async (m: DiscussionMember): Promise<void> => {
    setPicking(false);
    const r: OpResult = await op.run({ op_id: newOpId(), kind: 'discuss_reassign', payload: { discussion, message_id: claim.message_id, member: m.key } });
    if (r.phase === 'done') toast.success(opWords('done', r.message));
    else toast.error(r.phase === 'unsent' ? r.message : opWords(r.phase, r.message));
  };
  return (
    <span className="dz-claimw" ref={box}>
      <button
        type="button"
        className={`dz-claim by-${tag.by}${open ? ' open' : ''}`}
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        title={[tag.reason, ...(before.length ? ['改派前：', ...before] : [])].join('\n')}
        data-testid="claim-chip"
        data-by={tag.by}
      >
        <span className="dz-layer">{tag.layer}</span>
        {tag.sure ? <span className="dz-sure">{tag.sure}</span> : null}
        <span className="dz-to">→ {tag.to}</span>
        {tag.before ? <span className="dz-prev">改派过 {tag.before} 次</span> : null}
        <ChevronDown className="dz-d" aria-hidden="true" />
      </button>
      {open ? (
        <span className="dz-pop" role="dialog" aria-label="由谁接">
          <span className="dz-pl"><b>{tag.layer}</b>{tag.sure ? ` · ${tag.sure}` : ''} → {tag.to}</span>
          {tag.reason ? <span className="dz-pr">原因：{tag.reason}</span> : null}
          {claim.code && claim.by === 'fallback' ? <span className="dz-pr t3">路由没给结果：{claim.code}</span> : null}
          {before.length ? (
            <span className="dz-hist">
              <span className="dz-hh">改派前</span>
              {before.map((line: string, i: number) => <span key={i} className="dz-hl">{line}</span>)}
            </span>
          ) : null}
          {canReassign ? (
            picking ? (
              <span className="dz-picks" role="menu" aria-label="改派给">
                {choices.map((m: DiscussionMember) => (
                  <button type="button" role="menuitem" key={m.key} className="dz-pick" onClick={() => void reassign(m)} data-key={m.key}>
                    <MemberFace m={m} size={18} />
                    <span>{m.name}</span>
                    {claim.members.includes(m.key) ? <Check className="dz-on" aria-label="现在接它的" /> : null}
                  </button>
                ))}
              </span>
            ) : (
              <button type="button" className="btn sm dz-rbtn" onClick={() => setPicking(true)} disabled={op.busy} data-testid="reassign-open">
                <ArrowRightLeft aria-hidden="true" />改派
              </button>
            )
          ) : null}
          {op.line ? <span className={`dz-pr${op.phase === 'failed' || op.phase === 'unsent' ? ' bad' : ''}`}>{op.line}</span> : null}
        </span>
      ) : null}
    </span>
  );
};

/**
 * 接力在走时的一条：步骤格（第几位）、现在谁在回、后面排着谁，和「停止接力」（discuss_stop；只停接力，不暂停讨论组）。
 * 讨论组页带 discussion，大厅带 room
 */
export const BatonBar: React.FC<{
  chain: BatonChain;
  name: (key: string) => string;
  face?: (key: string) => React.ReactNode;
  stop: { discussion: string } | { room: true } | null;
}> = ({ chain, name, face, stop }) => {
  const op = useOutboxOp();
  const pr = chainProgress(chain);
  const run = async (): Promise<void> => {
    if (!stop) return;
    const r: OpResult = await op.run({ op_id: newOpId(), kind: 'discuss_stop', payload: { ...stop } });
    if (r.phase === 'done') toast.success(opWords('done', r.message));
    else toast.error(r.phase === 'unsent' ? r.message : opWords(r.phase, r.message));
  };
  return (
    <div className="dz-baton" role="status" data-testid="baton-bar">
      <span className="dz-bl">接力</span>
      <StepCells done={pr.done} total={pr.total} />
      <span className="dz-bn mono">{pr.done}/{pr.total}</span>
      <span className="dz-bw">
        {pr.now ? <>{face ? face(pr.now) : null}<b>{name(pr.now)}</b> 在回</> : chain.state === 'waiting' ? '排着，等前面的接力走完' : ''}
        {pr.next.length ? <span className="t3"> · 后面：{pr.next.map(name).join(' → ')}</span> : null}
      </span>
      <span className="sp" />
      {op.phase === 'failed' || op.phase === 'unsent' ? <span className="dz-bad">{op.phase === 'unsent' ? op.message : op.line}</span> : null}
      {stop ? (
        <button type="button" className="btn sm" onClick={() => void run()} disabled={op.busy || op.phase === 'done'} data-testid="baton-stop">
          <Square aria-hidden="true" />{op.busy ? '正在停…' : '停止接力'}
        </button>
      ) : null}
    </div>
  );
};

/** 成员的专项有题等你：一行提示，点了去那个专项 */
export const AskHint: React.FC<{ asks: MemberAsk[] }> = ({ asks }) => (asks.length ? (
  <div className="dz-asks" role="note" data-testid="member-asks">
    <span className="dz-aw">等你</span>
    {asks.map((a: MemberAsk) => (
      <Link key={a.project} to={`/projects/${encodeURIComponent(a.project)}`} className="dz-ask">
        <MemberFace m={a.member} size={16} />
        {a.member.name} 的专项有 {a.n} 道题在等你 ›
      </Link>
    ))}
  </div>
) : null);

/** 牵头人那一格：选中的成员才能设为牵头人 */
const HostPick: React.FC<{ on: boolean; can: boolean; onPick: () => void }> = ({ on, can, onPick }) =>
  on ? <span className="dz-host on"><Crown aria-hidden="true" />牵头人</span>
    : can ? <button type="button" className="dz-host" onClick={onPick}>设为牵头人</button> : null;

/** 能拉进来的成员（管家、开着的专项）连同讨论组里现有的（专项做完了的也列出来，好移出） */
function pool(data: DiscussionsData | undefined, d?: DiscussionSummary): DiscussionMember[] {
  const out: DiscussionMember[] = [...(data?.candidates ?? [])];
  for (const m of d?.members ?? []) if (!out.some((x: DiscussionMember) => x.key === m.key)) out.push(m);
  return out;
}

/**
 * 新建讨论组、管理讨论组（d 给了就是管理）：勾选成员（管家和开着的专项负责人，最多 8 位）、组名、牵头人；
 * 管理时还有暂停或恢复、删除（原地两步确认）。新建好了跳进新的讨论组
 */
export const DiscussionDialog: React.FC<{ data: DiscussionsData | undefined; d?: DiscussionSummary; onClose: () => void }> = ({ data, d, onClose }) => {
  const qc = useQueryClient();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const op = useOutboxOp();
  const side = useOutboxOp();
  const max: number = data?.limits.members ?? 8;
  const titleMax: number = data?.limits.title ?? 60;
  const all: DiscussionMember[] = pool(data, d);
  const [f, setF] = useState<GroupForm>(() => (d
    ? { title: d.title, members: d.members.map((m: DiscussionMember) => m.key), host: d.host }
    : { title: '', members: [], host: '' }));
  const [err, setErr] = useState<string>('');
  const [sure, setSure] = useState<boolean>(false);
  const name = (k: string): string => all.find((m: DiscussionMember) => m.key === k)?.name ?? k;
  const problem: string = groupError(f, max, titleMax);
  const change = d ? updatePayload(d, f) : null;
  const pick = (k: string): void => {
    setErr('');
    setF((cur: GroupForm) => toggleMember(cur, k, all));
  };
  const said = (r: OpResult): string => (r.phase === 'unsent' ? r.message : opWords(r.phase, r.message));
  const submit = async (): Promise<void> => {
    if (problem || op.busy) return;
    if (d) {
      if (!change) {
        onClose();
        return;
      }
      const r: OpResult = await op.run({ op_id: newOpId(), kind: 'discuss_update', payload: { ...change } }, true);
      if (r.phase !== 'done') {
        setErr(said(r));
        return;
      }
      toast.success(said(r));
      onClose();
      return;
    }
    const before = new Set<string>((qc.getQueryData<DiscussionsResponse | null>(DISCUSSIONS_KEY)?.data.items ?? []).map((x: DiscussionSummary) => x.id));
    const title: string = f.title.trim();
    const r: OpResult = await op.run({
      op_id: newOpId(), kind: 'discuss_create',
      payload: { ...(title ? { title } : {}), members: [...f.members], ...(f.host ? { host: f.host } : {}) },
    }, true);
    if (r.phase !== 'done') {
      setErr(said(r));
      return;
    }
    toast.success(said(r));
    onClose();
    if (r.settled) await r.settled;
    const got: DiscussionSummary | null = createdOne(qc.getQueryData<DiscussionsResponse | null>(DISCUSSIONS_KEY)?.data.items ?? [], before, title);
    if (got) nav(discussionTo(got.id));
  };
  const pause = async (): Promise<void> => {
    if (!d) return;
    const r: OpResult = await side.run({ op_id: newOpId(), kind: 'discuss_update', payload: { discussion: d.id, state: d.state === 'stopped' ? 'active' : 'stopped' } });
    if (r.phase === 'done') toast.success(said(r));
    else setErr(said(r));
  };
  const remove = async (): Promise<void> => {
    if (!d) return;
    const r: OpResult = await side.run({ op_id: newOpId(), kind: 'discuss_remove', payload: { discussion: d.id } }, true);
    if (r.phase !== 'done') {
      setSure(false);
      setErr(said(r));
      return;
    }
    toast.success(said(r));
    onClose();
    nav('/butler');
  };
  const asks: MemberAsk[] = memberAsks(all.filter((m: DiscussionMember) => f.members.includes(m.key)), snap);
  const askOf = (k: string): number => asks.find((a: MemberAsk) => a.project === k)?.n ?? 0;
  const busy: boolean = op.busy || side.busy;
  const foot = (
    <>
      <span className={`dg-say${err || (problem && f.members.length) ? ' bad' : ''}`} role={err ? 'alert' : 'status'}>
        {err || (op.busy ? op.line : side.busy ? side.line : f.members.length ? problem || `已选 ${f.members.length}/${max} 位，牵头人 ${f.host ? name(f.host) : '—'}` : `选 1 到 ${max} 位成员`)}
      </span>
      <button type="button" className="btn sm txt" onClick={onClose} disabled={busy}>取消</button>
      <button type="button" className="btn sm pri" onClick={() => void submit()} disabled={busy || !!problem || (!!d && !change)} data-testid="discussion-submit">
        {d ? '保存' : '新建'}
      </button>
    </>
  );
  return (
    <Dialog
      title={d ? '管理讨论组' : '新建讨论组'}
      sub={d ? <>「{d.title}」：改成员、组名、牵头人，暂停或删除</> : '拉几位负责人（可以再加管家）一起聊：不 @ 时按职责认领由谁接，@ 几位就依次接手'}
      onClose={onClose}
      busy={busy}
      testid={d ? 'discussion-manage' : 'discussion-create'}
      foot={foot}
    >
      <Field label="组名" htmlFor="dz-title" optional count={{ n: charCount(f.title), max: titleMax }} hint={f.title.trim() ? undefined : `不填就叫“${titleOf(f, name) || '成员名'}”`}>
        <input id="dz-title" className="dg-in" value={f.title} maxLength={titleMax * 2} placeholder="例如：发版前对齐" onChange={(e) => setF({ ...f, title: e.target.value })} />
      </Field>
      <Field label={`成员（${f.members.length}/${max}）`} hint="牵头人：没人接、认领路由拿不准时由它兜底接话，默认第一位负责人">
        <div className="dz-mlist" role="group" aria-label="成员">
          {all.length ? all.map((m: DiscussionMember) => {
            const on: boolean = f.members.includes(m.key);
            const full: boolean = !on && f.members.length >= max;
            const n: number = askOf(m.key);
            return (
              <div key={m.key} className={`dz-mrow${on ? ' on' : ''}${full ? ' full' : ''}`} data-key={m.key}>
                <label className="dz-mpick">
                  <input type="checkbox" checked={on} disabled={full} onChange={() => pick(m.key)} aria-label={`${on ? '移出' : '加入'} ${m.name}`} />
                  <MemberFace m={m} size={24} />
                  <span className="dz-mt">
                    <span className="dz-mn">
                      {m.name}
                      {m.standing ? <span className="dz-standing" title="常驻专项"><Pin aria-hidden="true" />常驻</span> : null}
                      {m.kind === 'lead' && m.project && m.project !== m.name ? <span className="dz-proj">专项「{m.project}」</span> : null}
                    </span>
                    <span className="dz-ms">{m.scope || (m.kind === 'butler' ? '通用的那一位：什么都能接' : '还没写职责：认领时按专项名判断')}</span>
                  </span>
                </label>
                {n && on ? <Link to={`/projects/${encodeURIComponent(m.key)}`} className="dz-mask" title="去回答">{n} 道题等你 ›</Link> : null}
                <HostPick on={f.host === m.key} can={on} onPick={() => setF({ ...f, host: m.key })} />
              </div>
            );
          }) : <p className="t3 dz-none">还没有能拉进来的成员：先新建一位负责人，或开着管家</p>}
        </div>
      </Field>
      {d ? (
        <div className="dz-danger">
          <button type="button" className="btn sm" onClick={() => void pause()} disabled={busy} data-testid="discussion-pause">
            {d.state === 'stopped' ? <><Play aria-hidden="true" />恢复</> : <><Pause aria-hidden="true" />暂停</>}
          </button>
          <span className="t3 dz-dn">{d.state === 'stopped' ? '暂停着：成员不接话，你说的话照样记下' : '暂停后成员不再接话，正在走的接力也一并停下'}</span>
          <span className="sp" />
          {sure ? (
            <span className="dz-confirm" role="group" aria-label="确认删除">
              <span>删除「{d.title}」？记录会挪走，能找回</span>
              <button type="button" className="btn sm dz-del" onClick={() => void remove()} disabled={busy} data-testid="discussion-remove-confirm">确认删除</button>
              <button type="button" className="btn sm txt" onClick={() => setSure(false)} disabled={busy}>取消</button>
            </span>
          ) : (
            <button type="button" className="btn sm txt dz-del" onClick={() => setSure(true)} disabled={busy} data-testid="discussion-remove">
              <Trash2 aria-hidden="true" />删除
            </button>
          )}
        </div>
      ) : null}
    </Dialog>
  );
};
