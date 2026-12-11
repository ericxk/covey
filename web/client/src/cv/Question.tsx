import React, { useState } from 'react';
import { Check, ChevronDown, ChevronRight, CircleHelp } from 'lucide-react';
import { toast } from 'sonner';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import type { OutboxView, QuestionItem, QuestionOption, QuestionView } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { isOverlayPhase, type PendingOp } from '@client/src/data/pendingOps';
import { useSendOutbox, useTopicOverlayOps, useTrackedOp } from './sendOp';
import { errorText, shortWhen } from './format';
import { BREAK_KEY, SEND_KEY } from './composerText';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { answerAct, priorAnswer } from './opTrack';
import { afterSend } from '@client/src/lib/idle';
import { isRecommended, withoutRecommended } from './recommended';
import { canDelegateQuestion } from './questionDelegate';

export { canDelegateQuestion };

// 推荐标的认法只有一份（recommended.ts，来自 core/look.py）：以前这里自写的正则把“不推荐……”也标成推荐，又认不出 (Recommended)
export const isRec = (o: QuestionOption): boolean => isRecommended(o.label);
export const cleanLabel = (o: QuestionOption): string => withoutRecommended(o.label);

/** 单选、有选项、只有一道：看板上点选项就能答 */
export const quickAnswerable = (q: QuestionView): boolean =>
  q.questions.length === 1 && !q.questions[0].multiple && q.questions[0].options.length > 0;

/** 一道题的回答：选项原文（多选是列表）、自己写的字，或 {skip: true}（不回答此题，Covey v20） */
type AnswerValue = string | string[] | { skip: true };
/** 一次动作是哪一种：提交回答、不处理、撤销不处理、停止、先等我 */
type QuestionAct = 'answer' | 'aside' | 'restore' | 'stop' | 'hold_auto';

/** 发出一条动作；结果（已发出 → 已执行 / 失败）由对话里的 OpStatus 从 outbox 行读出，这里只管发。发请求本身失败时写进 error。 */
function useAnswer(topicKey: string): {
  send: (q: QuestionView, answers: Record<string, AnswerValue>, note?: string, skipAll?: boolean) => void;
  delegate: (q: QuestionView, note?: string) => void;
  aside: (q: QuestionView) => void;
  restore: (q: QuestionView) => void;
  stop: () => void;
  pending: boolean;
  error: string;
  opId: string;
  /** 这条动作的请求已经写进网页库（POST 回来了） */
  posted: boolean;
  act: QuestionAct | '';
} {
  const m = useSendOutbox();
  const [error, setError] = useState<string>('');
  const [opId, setOpId] = useState<string>('');
  const [postedId, setPostedId] = useState<string>('');
  const [act, setAct] = useState<QuestionAct | ''>('');
  const fire = (what: QuestionAct, payload: Record<string, unknown>): void => {
    const id: string = newOpId();
    // 先发请求、下一个任务再改界面（T1081，同停止按钮）：点击里直接改状态，整段对话重画排在请求前面
    m.mutate(
      { op_id: id, kind: what === 'stop' ? 'stop' : 'answer', topic_key: topicKey, payload },
      { onSuccess: () => setPostedId(id), onError: (e: Error) => setError(errorText(e)) },
    );
    afterSend(() => {
      setError('');
      setOpId(id);
      setAct(what);
    });
  };
  return {
    pending: m.isPending,
    error,
    opId,
    posted: !!opId && postedId === opId,
    act,
    send: (q: QuestionView, answers: Record<string, AnswerValue>, note = '', skipAll = false): void =>
      fire('answer', { token: q.token, ...(skipAll ? { skip: true } : {}), answers, note: note.trim() }),
    delegate: (q: QuestionView, note = ''): void =>
      fire('answer', { token: q.token, delegate: true, note: note.trim() }),
    aside: (q: QuestionView): void => fire('aside', { token: q.token, aside: true }),
    restore: (q: QuestionView): void => fire('restore', { token: q.token, restore: true }),
    stop: (): void => fire('stop', {}),
  };
}

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
interface Choice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}
const NONE: Choice = { picked: [], typed: '', skip: false, other: false };

/**
 * 一张问题的回答，和飞书问题卡对齐：
 * - 每道题：点选项；选项都不合适时“都不合适，自己写”；不想答选“不回答此题”。三样互斥。
 * - 只有一道题：底部输入框就是这道题的回答框。没点选项时写的字是“自己写的回答”，点了选项或“不回答此题”时写的字是随回答带上的补充说明。
 * - 几道题：自己写的回答在面板里各有一个框；底部输入框写的是补充说明。写了补充说明，没处理的题算“不回答此题”（不是同意），
 *   只写补充说明就是题都不答（说问题不合适、给新要求、想先问一句都写这里）；没写时每题都处理了才能提交。
 * - 按钮只有“提交回答”和“不处理”（先放下，话题下一轮前可撤销），同飞书问题卡（T631，Covey v29）。
 */
export interface QuestionForm {
  question: QuestionView | null;
  /** 只有一道题：底部输入框就是它的回答框 */
  single: boolean;
  choices: Record<string, Choice>;
  choice: (q: QuestionItem) => Choice;
  pick: (q: QuestionItem, o: QuestionOption) => void;
  type: (q: QuestionItem, v: string) => void;
  /** 不回答此题（再点一次取消） */
  skipOne: (q: QuestionItem) => void;
  /** 都不合适，自己写（再点一次取消） */
  writeOwn: (q: QuestionItem) => void;
  /** 这道题处理了没有（几道题时；只有一道题时底部输入框的字也算） */
  answered: (q: QuestionItem, text?: string) => boolean;
  /** 底部输入框有 text 时，能不能提交回答（几道题时写了补充说明就能交，没处理的题算不回答） */
  complete: (text: string) => boolean;
  /** 还没处理的题数（几道题时；底部输入框的字不算） */
  missing: number;
  submit: (text: string) => void;
  /** 跳过全部题目，只发底部补充说明 */
  submitSkipAll: (text: string) => void;
  /** 常规低风险单题一键「交给你定」 */
  delegate: (text?: string) => void;
  aside: () => void;
  restore: () => void;
  stop: () => void;
  /** 最近这次动作是哪一种 */
  act: QuestionAct | '';
  /** sending：请求还在路上；sent：写进网页库了，等 Covey（T765 F2：以前 op_id 一设就算 sent）；done、failed 是 Covey 的回执 */
  phase: 'idle' | 'sending' | 'sent' | 'done' | 'failed';
  failedMsg: string;
  /** 没办成是因为请求本身没发出去（网络、校验），不是 Covey 说不行 */
  unsent: boolean;
  /** 等待回执超时后进入“等 Covey 确认”，保持锁定不静默回滚 */
  awaitingConfirm: boolean;
  locked: boolean;
  pending: boolean;
  /** 几道题没答完就按了 Enter：面板上标出没答的题 */
  nudged: boolean;
  nudge: () => void;
}

const free = (q: QuestionItem): boolean => q.options.length === 0;

export function useQuestionForm(topicKey: string, question: QuestionView | null, ops: OutboxView[] = []): QuestionForm {
  const token: string = question?.token ?? '';
  const [state, setState] = useState<{ token: string; choices: Record<string, Choice>; nudged: boolean }>({ token, choices: {}, nudged: false });
  // 换了一张题：选过的、写过的都清掉
  const cur = state.token === token ? state : { token, choices: {}, nudged: false };
  const ans = useAnswer(topicKey);
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  const [askedFor, setAskedFor] = useState<string>('');
  const own: boolean = askedFor === token;
  // 刷新或切换回来时，从统一 pendingOps 薄层读取这张题尚未收敛的答题/不处理/撤销操作
  const pendingOp: PendingOp | undefined = (() => {
    if (!token) return undefined;
    let latest: PendingOp | undefined;
    for (const op of topicOps) {
      if (op.intent.type === 'answer' && op.intent.token === token && isOverlayPhase(op.phase)) {
        if (question?.state === 'open' && op.intent.act === 'restore') continue;
        if (!latest || op.createdAt >= latest.createdAt) latest = op;
      }
    }
    return latest;
  })();
  // 不是这里刚发的：刷新、换页面回来或另一个窗口之前交过、新状态还没推来的，照发件行或 pendingOps 锁住、写同一行字
  const prior: OutboxView | null = !own && token ? priorAnswer(ops, token) : null;
  const opId: string = own ? ans.opId : pendingOp?.opId ?? prior?.op_id ?? '';
  const row: OutboxView | undefined = opId ? ops.find((o: OutboxView) => o.op_id === opId) : undefined;
  // 跟踪器问到的回执比话题的发件行早到（发件行要等下一次取话题）：两边谁先到听谁的
  const tr = useTrackedOp(opId || undefined);
  const got: string = row && row.state !== 'new' ? row.state : tr?.phase === 'done' || tr?.phase === 'failed' ? tr.phase : '';
  const unsent: boolean = (own && !!opId && !!ans.error) || (!own && pendingOp?.phase === 'unsent');
  const failedMsg: string = unsent
    ? (own ? ans.error : pendingOp?.error || '')
    : got === 'failed'
      ? (row && row.state === 'failed' ? row.message : tr?.message) || ''
      : '';
  const awaitingConfirm: boolean = !unsent && !got && (tr?.awaitingConfirm === true || tr?.phase === 'timeout' || pendingOp?.phase === 'awaiting_confirm');
  const phase: QuestionForm['phase'] = !opId
    ? 'idle'
    : unsent || got === 'failed'
      ? 'failed'
      : got === 'done'
        ? 'done'
        : own
          ? (ans.posted ? 'sent' : 'sending')
          : pendingOp?.phase === 'sending'
            ? 'sending'
            : 'sent';
  // 动作发出后锁住直到服务端状态收敛或明确拒绝；等满没回音（timeout）保持锁定并温和展示“等 Covey 确认”，不静默回滚闪跳
  const closing: boolean = own || !!prior || (!!pendingOp && pendingOp.intent.type === 'answer' && pendingOp.intent.act !== 'restore');
  const locked: boolean = (closing && (phase === 'sending' || phase === 'sent' || phase === 'done')) || (ans.pending && askedFor === token);
  const items: QuestionItem[] = question?.questions ?? [];
  const single: boolean = items.length === 1;
  const choice = (q: QuestionItem): Choice => cur.choices[q.id] ?? NONE;
  const set = (q: QuestionItem, c: Choice): void => setState({ ...cur, choices: { ...cur.choices, [q.id]: c } });
  const answered = (q: QuestionItem, text = ''): boolean => {
    const c: Choice = choice(q);
    if (c.skip || c.picked.length) return true;
    return single ? text.trim().length > 0 : c.typed.trim().length > 0;
  };
  const missing: number = single ? 0 : items.filter((q: QuestionItem) => !answered(q)).length;
  const complete = (text: string): boolean => {
    if (!question || !items.length) return false;
    if (single) return answered(items[0], text);
    return missing === 0 || text.trim().length > 0;
  };
  const fire = (f: () => void): void => {
    f();
    // 请求已经发出去（useAnswer.fire），下一个任务再锁面板、清掉选过的
    afterSend(() => {
      setAskedFor(token);
      setState({ token, choices: {}, nudged: false });
    });
  };
  const value = (q: QuestionItem): AnswerValue => {
    const c: Choice = choice(q);
    if (c.skip) return { skip: true };
    if (!c.picked.length) return c.typed.trim();
    return q.multiple ? c.picked : c.picked[0];
  };
  return {
    question,
    single,
    choices: cur.choices,
    choice,
    pick: (q: QuestionItem, o: QuestionOption): void => {
      const now: string[] = choice(q).picked;
      const on: boolean = now.includes(o.label);
      const next: string[] = q.multiple ? (on ? now.filter((x: string) => x !== o.label) : [...now, o.label]) : on ? [] : [o.label];
      set(q, { ...NONE, picked: next });
    },
    type: (q: QuestionItem, v: string): void => set(q, { ...NONE, other: !free(q), typed: v }),
    skipOne: (q: QuestionItem): void => set(q, choice(q).skip ? NONE : { ...NONE, skip: true }),
    writeOwn: (q: QuestionItem): void => set(q, choice(q).other ? NONE : { ...NONE, other: true }),
    answered,
    complete,
    missing,
    submit: (text: string): void => {
      if (!question || !complete(text)) return;
      const note: string = text.trim();
      const answers: Record<string, AnswerValue> = {};
      if (single) {
        const q: QuestionItem = items[0];
        const c: Choice = choice(q);
        if (!c.skip && !c.picked.length) {
          // 没点选项：底部写的字就是回答（不是选项原文的字，Covey 当作写的回答，同飞书卡上的回答框）
          answers[q.id] = note;
          fire(() => ans.send(question, answers, ''));
          return;
        }
        answers[q.id] = value(q);
        fire(() => ans.send(question, answers, note));
        return;
      }
      // 写了补充说明：没处理的题明说“不回答此题”；若全部题目都是跳过且有补充说明，同时带顶层 skip: true 对齐后端幂等判断
      for (const q of items) answers[q.id] = answered(q) ? value(q) : { skip: true };
      const allSkipped: boolean = items.every((q: QuestionItem) => {
        const v: AnswerValue = answers[q.id];
        return typeof v === 'object' && !Array.isArray(v) && v.skip === true;
      });
      fire(() => ans.send(question, answers, note, allSkipped && note.length > 0));
    },
    submitSkipAll: (text: string): void => {
      if (!question || !items.length) return;
      const note: string = text.trim();
      if (!note) return;
      const answers: Record<string, AnswerValue> = {};
      for (const q of items) answers[q.id] = { skip: true };
      fire(() => ans.send(question, answers, note, true));
    },
    delegate: (text = ''): void => {
      if (!question || !canDelegateQuestion(question)) return;
      fire(() => ans.delegate(question, text.trim()));
    },
    aside: (): void => {
      if (!question) return;
      ans.aside(question);
      afterSend(() => setAskedFor(token));
    },
    restore: (): void => {
      if (!question) return;
      ans.restore(question);
      afterSend(() => setAskedFor(token));
    },
    stop: (): void => {
      ans.stop();
      afterSend(() => setAskedFor(token));
    },
    act: own ? ans.act : pendingOp?.intent.type === 'answer' ? pendingOp.intent.act : prior ? answerAct(prior) : '',
    phase,
    failedMsg,
    unsent,
    awaitingConfirm,
    locked,
    pending: ans.pending,
    nudged: cur.nudged,
    nudge: (): void => setState({ ...cur, nudged: true }),
  };
}

/** 有题在等时，底部输入框的占位文字和下面那行小字 */
export function composerWords(form: QuestionForm, text: string): { placeholder: string; hint: string } {
  const q: QuestionView | null = form.question;
  const enter = `${SEND_KEY} 提交回答 · ${BREAK_KEY} 换行`;
  if (!q || !q.questions.length) return { placeholder: '输入回答', hint: enter };
  if (form.single) {
    const item: QuestionItem = q.questions[0];
    const c: Choice = form.choice(item);
    if (c.skip) return { placeholder: '补充不回答的原因（可选）', hint: enter };
    if (c.picked.length) return { placeholder: '补充说明（可选）', hint: enter };
    if (free(item) || c.other) return { placeholder: '输入回答', hint: enter };
    return { placeholder: '点上方选项，或直接输入回答', hint: enter };
  }
  const written: boolean = text.trim().length > 0;
  return {
    placeholder: `上方有 ${q.questions.length} 道题待答 · 写补充说明可直接跳过提交`,
    hint: !form.missing
      ? written ? `${SEND_KEY} 提交回答及补充说明` : enter
      : written
        ? `${SEND_KEY} 提交（其余 ${form.missing} 题记为跳过）`
        : `还有 ${form.missing} 题未选 · 填写补充说明也可跳过提交`,
  };
}

const SKIP_LABEL = '不回答此题';
const OWN_LABEL = '都不合适，自己写';
const ASIDE_TIP = '暂不处理这组问题，将从待办移除；下一轮开始前可随时撤销';

/** 暂不处理的时刻，后面带一个空格接正文；不是今天的带月-日 */
const hm = (at: number | null | undefined): string => (at ? `${shortWhen(at)} ` : '');

/** 选项下面那一行小按钮：都不合适自己写、不回答此题（比选项次要，选中时和选项一样描边） */
const Lesser: React.FC<{ on: boolean; label: string; disabled: boolean; onClick: () => void }> = ({ on, label, disabled, onClick }) => (
  <button
    type="button"
    disabled={disabled}
    aria-pressed={on}
    className="btn sm"
    style={on ? { borderColor: 'var(--a1)', color: 'var(--t1)', background: 'color-mix(in srgb,var(--a1) 10%,var(--s1))' } : { color: 'var(--t2)' }}
    onClick={onClick}
  >
    {on ? <><Check size={12} aria-hidden="true" />{' '}</> : null}
    {label}
  </button>
);

/** 话题页里的问题面板：编号选项、推荐标、背景，每题可以自己写或不回答；底下是提交回答、跳过只发补充说明、不处理和停止这个话题。 */
export const QuestionPanel: React.FC<{ form: QuestionForm; text: string; onWrite: () => void; onSubmitted?: () => void; readonly?: boolean }> = ({ form, text, onWrite, onSubmitted, readonly = false }) => {
  const desktop: boolean = useIsDesktop();
  const holdMut = useSendOutbox();
  const [folded, setFolded] = useState<boolean>(false);
  const [peekToken, setPeekToken] = useState<string>('');
  const [heldToken, setHeldToken] = useState<string>('');
  const [confirmStop, setConfirmStop] = useState<boolean>(false);
  const question: QuestionView | null = form.question;
  if (!question) return null;
  if (question.state !== 'open') return <AsidePanel form={form} />;
  const heldHere: boolean = heldToken === question.token;
  const autoHint: string = heldHere
    ? '已暂停本题夜间自动推进，会一直等你回复'
    : question.auto_advance_hint
      || (typeof question.auto_advance_at === 'number'
        ? `夜间自动推进：${new Date(question.auto_advance_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })} 前没人回，就按推荐项继续`
        : '');
  const locked: boolean = form.locked || readonly;
  const can: boolean = form.complete(text) && !locked;
  const peekOpen: boolean = peekToken === question.token;
  // 提交回答 / 不处理 / 停止后先乐观收起题面，避免大卡片一直锁在眼前；回执拒绝时 form.locked 自动解开并重展开原题
  const optimisticFold: boolean = !readonly && form.locked && !peekOpen;
  if (optimisticFold) {
    const foldHead: string = form.act === 'aside'
      ? '已暂不处理'
      : form.act === 'stop'
        ? '已请求停止话题'
        : '已提交回答';
    return (
      <div className="qc" data-testid="question-submitted-fold" aria-label={foldHead} style={{ borderColor: 'var(--line)', boxShadow: 'none' }}>
        <div className="qh" style={{ color: 'var(--t2)' }}>
          <Check style={{ width: 14, height: 14, color: 'var(--a1)' }} />
          <span>{foldHead}</span>
          <span className="t3" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: 400 }}>
            {question.questions[0]?.question ?? ''}
          </span>
          <button
            type="button"
            aria-expanded="false"
            onClick={() => setPeekToken(question.token)}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 2, background: 'none', border: 0, cursor: 'pointer', color: 'inherit', fontSize: 12 }}
          >
            查看原题 <ChevronRight style={{ width: 13, height: 13 }} />
          </button>
        </div>
        <PhaseLine form={form} />
      </div>
    );
  }
  if (folded) {
    return (
      <button type="button" className="qc" aria-expanded="false" onClick={() => setFolded(false)} style={{ display: 'flex', alignItems: 'center', gap: 8, width: '100%', cursor: 'pointer', color: 'var(--wait)', fontSize: 12, textAlign: 'left' }}>
        <CircleHelp style={{ width: 14, height: 14 }} />
        <span>等你 · 要你定 · 展开</span>
        <span className="t3" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{question.questions[0]?.question ?? ''}</span>
        <ChevronRight style={{ width: 14, height: 14 }} />
      </button>
    );
  }
  return (
    <div className="qc" aria-label="等你 · 要你定">
      <div className="qh">
        <CircleHelp />
        等你 · 要你定
        {question.questions.length > 1 ? <span className="t3">· {question.questions.length} 道题</span> : null}
        <span style={{ flex: 1 }} />
        <button
          type="button"
          aria-expanded="true"
          aria-label="收起问题"
          onClick={() => {
            if (peekOpen) setPeekToken('');
            else setFolded(true);
          }}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 2, background: 'none', border: 0, cursor: 'pointer', color: 'inherit', fontSize: 12 }}
        >
          收起 <ChevronDown style={{ width: 13, height: 13 }} />
        </button>
      </div>
      {question.questions.map((q: QuestionItem, qi: number) => {
        const c: Choice = form.choice(q);
        const flag: boolean = form.nudged && !form.single && !form.answered(q);
        const box: boolean = !form.single && !c.skip && (free(q) || c.other);
        // 自己写的回答框：没有选项的题在“不回答此题”上面，有选项的题在下面
        const answerBox: React.ReactNode = box ? (
              <textarea
                className="qa"
                rows={2}
                disabled={locked}
                value={c.typed}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => form.type(q, e.target.value)}
                placeholder={free(q) ? '这道题的回答' : '选项都不合适时，在这里写你的回答'}
                aria-label={`第 ${qi + 1} 题的回答`}
                style={{ marginTop: free(q) ? 0 : 6, ...(flag ? { borderColor: 'var(--wait)' } : {}) }}
              />
        ) : null;
        return (
          <div key={q.id} data-missing={flag ? '1' : undefined} style={{ marginBottom: 8 }}>
            {q.header ? <div className="mini-note">{q.header}</div> : null}
            <div className="qt" style={{ whiteSpace: 'pre-wrap' }}>
              {question.questions.length > 1 ? `${qi + 1}. ` : ''}
              {q.question}
              {q.multiple ? <span className="t3" style={{ fontWeight: 400, fontSize: 12 }}>（可多选）</span> : null}
              {flag ? <span style={{ color: 'var(--wait)', fontWeight: 400, fontSize: 12 }}> · 还没处理</span> : null}
            </div>
            {q.context ? <div className="t3" style={{ fontSize: 12, margin: '0 0 6px' }}>背景：{q.context}</div> : null}
            {free(q) ? null : (
            <div className="opts">
              {q.options.map((o: QuestionOption, i: number) => {
                const on: boolean = c.picked.includes(o.label);
                return (
                  <button
                    type="button"
                    key={o.label}
                    disabled={locked}
                    aria-pressed={on}
                    className={`opt${on ? ' sel' : ''}`}
                    style={desktop ? { height: 'auto', minHeight: 32, padding: '6px 10px' } : undefined}
                    onClick={() => {
                      form.pick(q, o);
                      if (form.single) onWrite();
                    }}
                  >
                    <span className="n">{i + 1}</span>
                    <span>
                      {cleanLabel(o)}
                      {o.description ? <span className="t3" style={{ display: 'block', fontSize: 12 }}>{o.description}</span> : null}
                    </span>
                    {/* 徽标在选项的第三列（tags.css），不占文字的位置，也不随文字长短被压窄 */}
                    {isRec(o) ? <span className="tag rec">推荐</span> : null}
                  </button>
                );
              })}
            </div>
            )}
            {free(q) ? answerBox : null}
            <div className="q-lesser" style={desktop ? { display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 } : undefined}>
              {free(q) ? null : (
                <Lesser
                  on={c.other}
                  label={OWN_LABEL}
                  disabled={locked}
                  onClick={() => {
                    form.writeOwn(q);
                    if (form.single) onWrite();
                  }}
                />
              )}
              <Lesser
                on={c.skip}
                label={SKIP_LABEL}
                disabled={locked}
                onClick={() => {
                  form.skipOne(q);
                  if (form.single) onWrite();
                }}
              />
            </div>
            {free(q) ? null : answerBox}
          </div>
        );
      })}
      {form.nudged && form.missing > 0 ? (
        <div className="t3" style={{ fontSize: 12, margin: '2px 0 0' }}>还有 {form.missing} 题未处理，可直接填写补充说明跳过。</div>
      ) : null}
      {autoHint ? (
        <div
          data-testid="question-auto-advance-bar"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
            fontSize: 12,
            color: 'var(--t2)',
            padding: '6px 10px',
            marginBottom: 8,
            borderRadius: 6,
            background: 'color-mix(in srgb, var(--wait) 8%, var(--s1))',
            border: '1px solid color-mix(in srgb, var(--wait) 24%, var(--line))',
          }}
        >
          <span>{autoHint}</span>
          {question.auto_advance_holdable && !heldHere && !readonly ? (
            <button
              type="button"
              className="btn sm"
              data-testid="question-hold-auto"
              disabled={locked || holdMut.isPending}
              onClick={() => {
                setHeldToken(question.token);
                holdMut.mutate(
                  { op_id: newOpId(), kind: 'answer', topic_key: question.topic_key, payload: { token: question.token, hold_auto: true } },
                  { onError: () => setHeldToken('') },
                );
              }}
            >
              先等我
            </button>
          ) : null}
        </div>
      ) : null}
      <div className="qf" style={{ flexWrap: 'wrap' }}>
        <button
          type="button"
          className="btn pri"
          disabled={!can}
          onClick={() => {
            form.submit(text);
            onSubmitted?.();
          }}
        >
          提交回答
        </button>
        {canDelegateQuestion(question) && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked}
            data-testid="question-delegate"
            title="交由模型按推荐或稳妥做法自行决定并继续推进"
            onClick={() => {
              form.delegate(text);
              onSubmitted?.();
            }}
          >
            交给你定
          </button>
        ) : null}
        {!form.single && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked}
            data-testid="question-skip-all"
            onClick={() => {
              if (text.trim()) {
                form.submitSkipAll(text);
                onSubmitted?.();
              } else {
                onWrite();
                toast.message('请在下方输入框写补充说明后按回车提交，上方题目将记为跳过');
              }
            }}
          >
            跳过题目，只发补充说明
          </button>
        ) : null}
        {question.extras ? (
          <button type="button" className="btn" disabled={locked} onClick={() => form.aside()} title={ASIDE_TIP}>
            不处理
          </button>
        ) : null}
        <span style={{ flex: 1 }} />
        {confirmStop ? (
          <span role="alertdialog" aria-label="确认停止" style={{ display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: 12 }}>
            确认停止当前话题？
            <button type="button" className="btn" disabled={form.pending} style={{ color: 'var(--fail)' }} onClick={() => { setConfirmStop(false); form.stop(); }}>
              停止
            </button>
            <button type="button" className="btn" onClick={() => setConfirmStop(false)}>取消</button>
          </span>
        ) : (
          <button type="button" className="btn" disabled={locked} style={{ color: 'var(--fail-t, var(--fail))' }} onClick={() => setConfirmStop(true)}>
            停止话题
          </button>
        )}
      </div>
      <PhaseLine form={form} />
    </div>
  );
};

/** 动作发出后的一行：没办成的原因、已发出等 Covey、超时等 Covey 确认、已执行 */
const PhaseLine: React.FC<{ form: QuestionForm }> = ({ form }) => {
  if (form.phase === 'failed') return <div role="alert" style={{ color: 'var(--fail)', fontSize: 12, marginTop: 6 }}>{opWords(form.unsent ? 'unsent' : 'failed', form.failedMsg)}，可以再试一次</div>;
  if (form.phase === 'sending') return <div role="status" className="t3" style={{ fontSize: 12, marginTop: 6 }}>{opWords('sending')}</div>;
  if (form.phase === 'sent' && form.awaitingConfirm) return <div role="status" className="t3" title={opWords('timeout')} style={{ fontSize: 12, marginTop: 6 }}>{AWAITING_CONFIRM_WORD}</div>;
  if (form.phase === 'sent') return <div role="status" className="t3" style={{ fontSize: 12, marginTop: 6 }}>{opWords('waiting')}</div>;
  if (form.phase !== 'done') return null;
  const words: string = form.act === 'aside' ? '已暂不处理，等待刷新' : form.act === 'restore' ? '已撤销，等待刷新'
    : form.act === 'stop' ? '已请求停止，题一并收掉' : '已提交，等待刷新';
  return <div role="status" className="t3" style={{ fontSize: 12, marginTop: 6 }}>{words}</div>;
};

/** 点了“不处理”、话题下一轮还没带走的题：一行说明和“撤销”（同飞书卡上的撤销） */
const AsidePanel: React.FC<{ form: QuestionForm }> = ({ form }) => {
  const question: QuestionView | null = form.question;
  if (!question || !question.restorable) return null;
  const busy: boolean = form.pending || (form.act === 'restore' && (form.phase === 'sending' || form.phase === 'sent' || form.phase === 'done'));
  return (
    <div className="qc" aria-label="暂不处理的问题" style={{ borderColor: 'var(--line)', boxShadow: 'none' }}>
      <div className="qh" style={{ color: 'var(--t2)' }}>
        <CircleHelp />
        {hm(question.closed_at)}已暂不处理 · {question.questions.length} 道题
        <span style={{ flex: 1 }} />
        <button type="button" className="btn" disabled={busy} onClick={() => form.restore()}>
          撤销
        </button>
      </div>
      <div className="t3" style={{ fontSize: 12, marginTop: 4 }}>
        这些题已标记为跳过，会在下一轮开始时告知模型；此前可随时撤销。
        {question.questions[0] ? ` 第一题：${question.questions[0].question.length > 40 ? `${question.questions[0].question.slice(0, 40)}…` : question.questions[0].question}` : ''}
      </div>
      <PhaseLine form={form} />
    </div>
  );
};
