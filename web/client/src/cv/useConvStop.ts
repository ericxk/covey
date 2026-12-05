import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import type { OutboxView, SnapshotTopic, TurnView, StopPayload } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { useSendOutbox, useTrackedOp } from './sendOp';
import { errorText } from './format';
import { isRunningTurn } from './lib';
import { opWords } from './opWords';
import { buildStopPayload, runningTargetJobId } from './queuedState';

export { buildStopPayload, runningTargetJobId } from './queuedState';

const TARGET_JOB_RE = /^[1-9]\d{0,11}$/u;

/**
 * 停止按钮：点了就写“正在停…”并禁用，直到话题不在跑、停止失败或等满了没回音。
 */
export function useConvStop({ topicKey, room, turns, running, outbox, topic, targetJobId }: {
  topicKey: string;
  room: { lead?: { key: string; project: string } } | undefined;
  turns: TurnView[];
  running: boolean;
  outbox: OutboxView[];
  topic: SnapshotTopic | undefined;
  /** 可选覆盖：专项负责人对话优先从自身轮次算出正在运行的任务号 */
  targetJobId?: string;
}): { stop: () => void; stopping: boolean } {
  // 停止：点了就写“正在停…”并禁用，直到话题不在跑（running 为假，按钮自己没了）、停止失败或等满了没回音。
  // 停止单用一个 mutation：和发言共用时，停止的 POST 还没回来又发了一句，react-query 只回调最后一次，停止的 onSuccess
  // 丢了，posted 一直是 false，这个话题的停止钮就一直锁着。
  // 记下点的时候在跑的是哪个任务（job）：“正在停…”只对它算，停下后排着的接着开跑、或 15 秒内新开一轮，停止钮照常能点
  const stopSend = useSendOutbox();
  const [stopOp, setStopOp] = useState<{ id: string; posted: boolean; job: string } | null>(null);
  const stopTr = useTrackedOp(stopOp?.id);
  // 没发出去的停止（请求失败可能比下面那个 0 毫秒的定时器还早回来，不记下就会被它复活成永远锁着的“正在停…”）和这一帧里刚点过的
  const stopFailed = useRef<Set<string>>(new Set());
  const stopClicked = useRef<string>('');
  const liveJob: string = useMemo(
    () => (targetJobId && TARGET_JOB_RE.test(targetJobId.trim()) ? targetJobId.trim() : runningTargetJobId(turns, topicKey)),
    [targetJobId, turns, topicKey],
  );
  // 话题停下了，这次停止就办完了
  useEffect(() => {
    if (!running) setStopOp(null);
  }, [running]);
  // 回执办成后最多锁 15 秒：到点重画一次，不靠别的数据刚好变了才放开
  useEffect(() => {
    if (!stopOp || stopTr?.phase !== 'done') return undefined;
    const timer: number = window.setTimeout(() => setStopOp((cur) => (cur?.id === stopOp.id ? null : cur)), Math.max(0, 15000 - (Date.now() - stopTr.at)));
    return () => window.clearTimeout(timer);
  }, [stopOp, stopTr?.phase, stopTr?.at]);
  const stop = (): void => {
    if (stopClicked.current) return; // 同一帧里连点：只发一条
    const id: string = newOpId();
    const job: string = liveJob;
    stopClicked.current = id;
    const settled = (): void => {
      if (stopClicked.current === id) stopClicked.current = '';
    };
    stopSend.mutate(
      // 专项页负责人的对话看的是大厅的轮次：带上 room，回执后连大厅一起取；带上 target_job_id 防止延迟送达误停下一轮
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: { ...buildStopPayload(!!room?.lead, job) } },
      {
        onSuccess: () => {
          settled();
          setStopOp({ id, posted: true, job });
        },
        onError: (e: Error) => {
          settled();
          stopFailed.current.add(id);
          setStopOp((cur) => (cur?.id === id ? null : cur));
          toast.error(opWords('unsent', errorText(e)));
        },
      },
    );
    // 点击里直接 setState 会在请求发出去之前先整页重画一遍（话题页很大，慢机器上晚发几百毫秒；微任务里 setState 也一样，
    // React 当它是点击里的更新）：放到下一个任务，请求发出以后再写“正在停…”；已经失败了的不写
    window.setTimeout(() => setStopOp((cur) => (stopFailed.current.has(id) || cur?.id === id ? cur : { id, posted: false, job })), 0);
  };
  const stopPending: boolean = outbox.some((o: OutboxView) => o.kind === 'stop' && o.state === 'new' && !o.payload?.job_id && !o.payload?.collab);
  // Covey 推来“已请求停止、还没停下”（v58，记录是 cancel_requested；刷新、别的窗口、飞书卡上点的停止也一样）
  const askedStop: boolean = running && (!!topic?.progress?.stopping || turns.some((t: TurnView) => isRunningTurn(t) && !!t.stopping));
  // 回执到了话题却还显示在跑（Covey 的新状态晚一步推来）也算正在停，最多再等 15 秒
  const stopping: boolean = stopPending || askedStop || (!!stopOp && (!stopOp.job || stopOp.job === liveJob)
    && (!stopOp.posted || stopTr?.phase === 'waiting' || (stopTr?.phase === 'done' && running && Date.now() - stopTr.at < 15000)));
  return { stop, stopping };
}
