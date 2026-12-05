import React, { useEffect, useRef, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { ListEnd, Paperclip, X } from 'lucide-react';
import { toast } from 'sonner';
import type { OutboxRequest, OutboxView, QueuedJobView, SnapshotTopic, StopPayload, TurnView } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, useTrackedOp, type OpResult } from './sendOp';
import { keepLocalImages, localImagesOf, removePending, useDraft, usePending, type LocalImage, type Pending, type PendingFile } from '@client/src/lib/conv-store';
import { ageMs, fmtWindow, shortWhen } from './format';
import { Md } from './Md';
import { QuestionPanel, type QuestionForm } from './Question';
import { bubbleWords, opWords } from './opWords';
import { progressNote, saidLabel, shownText } from './topicText';
import { Dot, useTick } from './ui';
import { oneLine, type Mark } from './jumpMarks';
import { SentImages, withoutImageLine } from './TurnImages';
import type { Group } from './collab';

/** 标签页现在看得见吗（大厅的已读位置只在看着的时候往前推，T992） */
export function usePageVisible(): boolean {
  const [v, setV] = useState<boolean>(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const on = (): void => setV(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  return v;
}

/** 大厅的未读分界线：画在第一条未读前面，留到你离开这一页（cv/unread.ts） */
export const UnreadLine: React.FC = () => (
  <div className="unread-line" data-unread-line="1" role="separator" aria-label="以下是没读过的">
    <span>以下未读</span>
  </div>
);

/** 输入框上沿的运行胶囊（T753，学 Granola、Persona）：话题在跑时写它此刻在干什么（progressNote：在等一条命令跑完 · 已 59 分钟），
 *  没有细节时写阶段或“在做”；可能卡住时换成可能卡住的点。自己每秒刷新，不带着整段对话重画 */
export const LivePill: React.FC<{ topic: SnapshotTopic }> = ({ topic }) => {
  // 写的是“已 1 分钟、已 30 秒”这种粗粒度，5 秒一刷就够（T1081 二期：以前每秒带着胶囊重画）
  const now: number = useTick(5000);
  const note = progressNote(topic.progress, now);
  return (
    <div className={`livepill${note.stuck ? ' stuck' : ''}`} role="status">
      <Dot tone={note.stuck ? 'stuck' : 'running'} />
      <span>{note.text || topic.progress?.phase || '在做'}</span>
    </div>
  );
};

/** 输入框下沿的上下文用量（T753）：知道窗口多大时前面一条细进度条，过八成变橙（快满了，下一轮可能先压缩）；不知道时只写用了多少 */
export const ContextMeter: React.FC<{ used: number; limit: number }> = ({ used, limit }) => {
  const pct: number = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <span className="cp-ctx" title={limit > 0 ? `上下文已用 ${pct}%` : undefined}>
      {limit > 0 ? (
        <span className={`cp-ctxbar${pct >= 80 ? ' full' : ''}`} aria-hidden="true">
          <i style={{ width: `${pct}%` }} />
        </span>
      ) : null}
      {limit > 0 ? `上下文 ${Math.round(used / 1000)}K / ${fmtWindow(limit)}` : `上下文 ${Math.round(used / 1000)}K`}
    </span>
  );
};

/** 认回显时容的钟差：Covey 记下你那一行的时刻和本页发出的时刻不是一台机器的钟 */
const ECHO_SKEW_MS = 120_000;

/** 刚发出的一句话（T765 F3）：发送中时半透明；写进网页库（POST 成功）就画成正式的样子，旁边写“✓ 已发出”；
 * Covey 回执后写它的回执原话（“已开下一轮”“已作为补充交给在做的任务 #…”），没办成写原因，没办成的可以关掉（opWords.ts bubbleWords） */
const PendingBubble: React.FC<{ p: Pending; row: OutboxView | undefined; onClose: () => void }> = ({ p, row, onClose }) => {
  const tr = useTrackedOp(p.id);
  const w = bubbleWords(p, row, tr);
  const failed: boolean = w.tone === 'bad';
  const text: string = w.text;
  const imgs: LocalImage[] = localImagesOf(p.files);
  return (
    <div className={`um${imgs.length ? ' has-img' : ''}`} style={{ opacity: w.faded ? 0.8 : 1 }}>
      <div className="um-tx">
        {p.text ? <Md body={p.text} said /> : null}
        {p.files?.some((f: PendingFile) => !f.src) ? (
          <div className="um-files">
            {p.files.filter((f: PendingFile) => !f.src).map((f: PendingFile, i: number) => (
              <span className="um-file" key={`${i}-${f.name}`}>
                <Paperclip /> {f.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <span className="tm" role={failed ? 'alert' : undefined} title={w.title || undefined} style={failed ? { color: 'var(--fail)' } : undefined}>
        {text}
        {failed ? (
          <button type="button" aria-label="关闭" onClick={onClose} style={{ marginLeft: 6, background: 'none', border: 0, cursor: 'pointer', color: 'inherit' }}>×</button>
        ) : null}
      </span>
      {imgs.length ? <SentImages images={imgs} /> : null}
    </div>
  );
};

/** 刚按排队模式发出去、还没落进 topic.queued_jobs 的乐观条目 */
const QueuedPendingRow: React.FC<{ idx: number; p: Pending; row: OutboxView | undefined; onClose: () => void }> = ({ idx, p, row, onClose }) => {
  const tr = useTrackedOp(p.id);
  const w = bubbleWords(p, row, tr);
  const failed: boolean = w.tone === 'bad';
  const preview: string = p.text.replace(/\s+/gu, ' ').trim() || (p.files?.length ? `（${p.files.length} 个附件）` : '（空）');
  const note: string = failed ? w.text : w.tone === 'ok' ? '已入队' : '排队中…';
  return (
    <div className={`qs-row pending${failed ? ' bad' : ''}`} data-testid="queued-pending-row">
      <span className="qs-n">{idx}</span>
      <span className="qs-tx" title={preview}>{preview}</span>
      <span className="qs-st" role={failed ? 'alert' : undefined}>{note}</span>
      {failed ? (
        <button type="button" className="qs-x" aria-label="关闭" onClick={onClose}>
          <X aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
};

/** 输入框上沿的待执行队列条（v72）：展示排在当前运行轮次后面的消息，支持单条撤回而不打断当前任务 */
export const QueuedStrip: React.FC<{
  topicKey: string;
  jobs: readonly QueuedJobView[];
  total?: number;
  outbox: readonly OutboxView[];
  running: boolean;
  roomLead?: boolean;
  canWithdraw: boolean;
}> = React.memo(function QueuedStrip({ topicKey, jobs, total: serverTotal, outbox, running, roomLead = false, canWithdraw }) {
  const qc: QueryClient = useQueryClient();
  const pending: Pending[] = usePending(topicKey);
  const [withdrawing, setWithdrawing] = useState<Record<string, string>>({});
  const alive = useRef<boolean>(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  const queuedPending: Pending[] = pending.filter((p: Pending) =>
    p.delivery === 'queue' && (running || jobs.length > 0) && !jobs.some((j: QueuedJobView) => j.message_id === `web-${p.id}`));

  useEffect(() => {
    setWithdrawing((cur: Record<string, string>) => {
      let changed = false;
      const next: Record<string, string> = {};
      for (const [jid, opId] of Object.entries(cur)) {
        if (jobs.some((j: QueuedJobView) => j.job_id === jid)) next[jid] = opId;
        else changed = true;
      }
      return changed ? next : cur;
    });
  }, [jobs]);

  const busyFromOutbox = new Set<string>(
    outbox
      .filter((o: OutboxView) => o.kind === 'stop' && o.state === 'new' && typeof o.payload?.job_id === 'string' && o.payload.job_id)
      .map((o: OutboxView) => String(o.payload.job_id)),
  );

  const release = (jobId: string, opId: string): void => {
    if (!alive.current) return;
    setWithdrawing((cur: Record<string, string>) => {
      if (cur[jobId] !== opId) return cur;
      const rest: Record<string, string> = { ...cur };
      delete rest[jobId];
      return rest;
    });
  };

  const withdraw = (job: QueuedJobView): void => {
    if (withdrawing[job.job_id] || busyFromOutbox.has(job.job_id)) return;
    const id: string = newOpId();
    setWithdrawing((cur: Record<string, string>) => ({ ...cur, [job.job_id]: id }));
    const body: OutboxRequest = {
      op_id: id,
      kind: 'stop',
      topic_key: topicKey,
      payload: { job_id: job.job_id, ...(roomLead ? { room: true } : {}) } satisfies StopPayload,
    };
    void sendOp(body, qc, undefined, () => !alive.current).then(async (r: OpResult) => {
      if (r.phase === 'unsent') {
        if (alive.current) toast.error(opWords('unsent', r.message));
      } else if (r.phase === 'timeout') {
        if (alive.current) toast.error(opWords('timeout'));
      } else if (r.phase === 'done') {
        await r.settled;
      }
      release(job.job_id, id);
    });
  };

  const shownCount: number = jobs.length + queuedPending.length;
  if (!shownCount) return null;
  const fullTotal: number = Math.max(serverTotal ?? 0, jobs.length) + queuedPending.length;
  const titleText: string = serverTotal && serverTotal > jobs.length
    ? `待执行队列 · 共 ${fullTotal} 条（仅显示前 ${jobs.length} 条）`
    : `待执行队列 · ${shownCount} 条`;

  return (
    <div className="qstrip" role="region" aria-label="待执行队列" data-testid="queued-strip">
      <div className="qs-hd">
        <ListEnd aria-hidden="true" />
        <span className="qs-title">{titleText}</span>
        <span className="qs-sub">当前轮结束后按顺序执行</span>
      </div>
      <div className="qs-list">
        {jobs.map((job: QueuedJobView, i: number) => {
          const busy: boolean = !!withdrawing[job.job_id] || busyFromOutbox.has(job.job_id);
          const oneLineText: string = job.text.replace(/\s+/gu, ' ').trim();
          return (
            <div className="qs-row" key={job.job_id} data-testid={`queued-job-${job.job_id}`}>
              <span className="qs-n">{i + 1}</span>
              <span className="qs-tx" title={job.text}>{oneLineText}</span>
              {canWithdraw ? (
                <button
                  type="button"
                  className="qs-del"
                  disabled={busy}
                  onClick={() => withdraw(job)}
                  aria-label={`撤回第 ${i + 1} 条排队消息`}
                >
                  {busy ? '撤回中…' : '撤回'}
                </button>
              ) : null}
            </div>
          );
        })}
        {queuedPending.map((p: Pending, i: number) => (
          <QueuedPendingRow
            key={p.id}
            idx={jobs.length + i + 1}
            p={p}
            row={outbox.find((o: OutboxView) => o.op_id === p.id)}
            onClose={() => removePending(topicKey, [p.id])}
          />
        ))}
      </div>
    </div>
  );
});

/**
 * 刚发出的那几句（T1081：单独订阅 pending，不带着整段对话重画）：发话时只有这一块跟着变。认回显（你那一行回来了、大厅里落成 ob-<op_id>、
 * 排进 topic.queued_jobs、回执办好过了 20 秒）就收掉。对话还空着、也没有刚发的，写“还没有对话。”
 */
export const PendingList: React.FC<{ topicKey: string; turns: TurnView[]; outbox: OutboxView[]; loaded: boolean; room: boolean; running?: boolean; queuedJobs?: readonly QueuedJobView[] }> = React.memo(function PendingList({ topicKey, turns, outbox, loaded, room, running = false, queuedJobs }) {
  const pending: Pending[] = usePending(topicKey);
  useEffect(() => {
    if (!pending.length || !loaded) return;
    const gone: string[] = [];
    for (const p of pending) {
      // 带附件的那一轮，Covey 在正文后面拼了附件块：比开头；只有附件没有字的，比“这之后来了你的一轮”
      // 补充进在跑的任务时，你那一行排在在跑那一轮前面、占了它原来的 seq（它挪到下一个）：同 seq 的，写下的时刻在发出之后（容两分钟钟差）也算回来了
      const back: TurnView | undefined = turns.find((t: TurnView) => t.role === 'owner'
        && (t.seq > p.baseSeq || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS))
        && (p.files?.length ? t.body.trim().startsWith(p.text.trim()) : t.body.trim() === p.text.trim()));
      const echoed: boolean = !!back;
      // 你那一行回来了：接着画这里的本地图（T933）。Covey 的图没到时不退回“附件：图片 N 张”，到了也不用再取一遍、不闪
      if (back) keepLocalImages(back.key, localImagesOf(p.files));
      const inQueue: boolean = !!queuedJobs?.some((j: QueuedJobView) => j.message_id === `web-${p.id}`);
      const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
      const landed: boolean = room && turns.some((t: TurnView) => t.key === `ob-${p.id}`);
      if (echoed || landed || inQueue || (row?.state === 'done' && (ageMs(p.at) ?? 0) > 20000)) gone.push(p.id);
    }
    if (gone.length) removePending(topicKey, gone);
  }, [pending, turns, outbox, loaded, topicKey, room, queuedJobs]);
  const visiblePending: Pending[] = pending.filter((p: Pending) => !(p.delivery === 'queue' && (running || (queuedJobs?.length ?? 0) > 0)));
  return (
    <>
      {loaded && !turns.length && !visiblePending.length && !(queuedJobs?.length) ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>还没有对话。</p> : null}
      {visiblePending.map((p: Pending) => (
        <PendingBubble key={p.id} p={p} row={outbox.find((o: OutboxView) => o.op_id === p.id)} onClose={() => removePending(topicKey, [p.id])} />
      ))}
    </>
  );
});

/** 问题面板：读底部输入框的字（有题在等时它就是回答），单独订阅草稿，打字时只有它和输入框跟着变 */
export const QuestionSlot: React.FC<{ topicKey: string; form: QuestionForm; onWrite: () => void; readonly?: boolean }> = ({ topicKey, form, onWrite, readonly = false }) => {
  const text: string = useDraft(topicKey);
  return <QuestionPanel key={form.question?.token ?? ''} form={form} text={text} onWrite={onWrite} readonly={readonly} />;
};

/** 聊天样式（管家、负责人）的刻度：你说的每一句；卡片正文是紧跟着的那条回答 */
export function chatMarks(groups: Group[]): Mark[] {
  const out: Mark[] = [];
  for (const g of groups) {
    const reply: string = g.agent && g.agent.role !== 'event' ? oneLine(g.agent.body, 160) : '';
    for (const o of g.owner) {
      const said: string = oneLine(withoutImageLine(shownText(o), o.images), 90);
      const by: boolean = !!(o.by && o.by !== 'owner') || !!o.via;
      out.push({
        seq: o.seq,
        topicKey: o.topic_key,
        title: said || (o.images?.length ? '（图片）' : '（空）'),
        body: reply,
        meta: `${by ? `${saidLabel(o, !!o.answers?.length)} · ` : ''}${shortWhen(o.started_at)}`,
        quiet: by,
      });
    }
  }
  return out;
}
