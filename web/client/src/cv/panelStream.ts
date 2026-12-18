/**
 * 插件面板实时事件流状态机（数据约定 v110，零 React / DOM 依赖）：
 * - 先拉 /snapshot 建立初始游标与状态，按 stream_mode 决定优先 SSE（/stream）还是长轮询（/events）；
 * - SSE 入口遇 HTTP 409 { fallback: 'long_poll' } 或运行中收到 event: fallback 自动切长轮询，不闪红错；
 * - 收到 SSE event: reset 或长轮询 reset: true 时重拉 /snapshot 补齐窗口空洞；
 * - 收到 SSE event: gone 或 404 时立即停止并通知宿主进入解绑态；
 * - 网络波动与长轮询 waited: false 时保留画面、按指数退避（1s → 2s → 5s）重连。
 */
import {
  PANEL_EVENTS_KEPT,
  PANEL_POLL_EVENTS,
  PANEL_POLL_WAIT_SECONDS,
  PANEL_SNAPSHOT_EVENTS,
  type PanelEvent,
  type PanelEventsPollResponse,
  type PanelPayloadRef,
  type PanelSnapshotResponse,
} from '@shared/api.interface';

export type PanelStreamStatus = 'connecting' | 'live_sse' | 'live_poll' | 'reconnecting' | 'gone' | 'unauthorized' | 'error';

export interface SseFrame {
  id: string;
  event: string;
  data: string;
}

const SSE_RETRY_MIN_MS = 500;
const SSE_RETRY_MAX_MS = 60_000;
const SSE_SHORT_MS = 2000;
const POLL_FAST_EMPTY_MS = 1000;

/** 增量 SSE 帧解析器：兼容 LF/CRLF、多行 data:、id:、event:、retry: 指令与注释保活行 */
export function createSseParser(
  onFrame: (frame: SseFrame) => void,
  onRetry?: (retryMs: number) => void,
): {
  push: (chunk: string) => void;
  finish: () => void;
} {
  let buf = '';
  let curId = '';
  let curEvent = 'message';
  let curData: string[] = [];

  const dispatch = (): void => {
    if (curData.length === 0) {
      curEvent = 'message';
      return;
    }
    onFrame({ id: curId, event: curEvent || 'message', data: curData.join('\n') });
    curEvent = 'message';
    curData = [];
  };

  const handleLine = (rawLine: string): void => {
    const line: string = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
    if (line === '') {
      dispatch();
      return;
    }
    if (line.startsWith(':')) return;
    const colon: number = line.indexOf(':');
    const field: string = colon < 0 ? line : line.slice(0, colon);
    let value: string = colon < 0 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') curEvent = value || 'message';
    else if (field === 'data') curData.push(value);
    else if (field === 'id' && !value.includes('\0')) curId = value;
    else if (field === 'retry' && /^\d+$/u.test(value)) {
      const parsed: number = Number.parseInt(value, 10);
      if (Number.isSafeInteger(parsed) && parsed >= 0) {
        onRetry?.(Math.max(SSE_RETRY_MIN_MS, Math.min(parsed, SSE_RETRY_MAX_MS)));
      }
    }
  };

  return {
    push(chunk: string): void {
      buf += chunk;
      let nl: number = buf.indexOf('\n');
      while (nl >= 0) {
        handleLine(buf.slice(0, nl));
        buf = buf.slice(nl + 1);
        nl = buf.indexOf('\n');
      }
    },
    finish(): void {
      if (buf) {
        handleLine(buf);
        buf = '';
      }
      dispatch();
    },
  };
}

const BACKOFF_STEPS_MS: readonly number[] = [1000, 2000, 5000];

export function panelBackoffMs(attempt: number): number {
  const idx: number = Math.max(0, Math.min(Math.floor(attempt), BACKOFF_STEPS_MS.length - 1));
  return BACKOFF_STEPS_MS[idx];
}

/** 在基础退避步进上叠加 ±25% 随机抖动，防止断流或网关早退时同步重试风暴 */
export function panelBackoffWithJitterMs(attempt: number, floorMs = 0): number {
  const base: number = Math.max(panelBackoffMs(attempt), floorMs);
  const r: number = Math.max(0, Math.min(1, Math.random()));
  return Math.max(250, Math.round(base * (0.75 + r * 0.5)));
}

/** 按 seq 去重升序合并面板事件，最多保留近 cap 条 */
export function mergePanelEvents(
  existing: readonly PanelEvent[],
  incoming: readonly PanelEvent[],
  cap = PANEL_EVENTS_KEPT,
): PanelEvent[] {
  const bySeq = new Map<number, PanelEvent>();
  for (const ev of existing) bySeq.set(ev.seq, ev);
  for (const ev of incoming) bySeq.set(ev.seq, ev);
  const sorted: PanelEvent[] = [...bySeq.values()].sort((a: PanelEvent, b: PanelEvent) => a.seq - b.seq);
  return sorted.length > cap ? sorted.slice(sorted.length - cap) : sorted;
}

export type PanelSnapshotFetchResult =
  | { kind: 'ok'; snapshot: PanelSnapshotResponse }
  | { kind: 'gone' }
  | { kind: 'unauthorized' };

export type PanelEventsFetchResult =
  | { kind: 'ok'; poll: PanelEventsPollResponse }
  | { kind: 'gone' }
  | { kind: 'unauthorized' };

export interface PanelStreamDeps {
  fetchSnapshot: (
    topicKey: string,
    pluginId: string,
    panelId: string,
    opts: { turn?: string; limit?: number; signal: AbortSignal },
  ) => Promise<PanelSnapshotFetchResult>;
  fetchEvents: (
    topicKey: string,
    pluginId: string,
    panelId: string,
    opts: { afterSeq: number; turn?: string; wait: number; limit: number; signal: AbortSignal },
  ) => Promise<PanelEventsFetchResult>;
  openStream: (
    topicKey: string,
    pluginId: string,
    panelId: string,
    opts: { afterSeq: number; turn?: string; lastEventId?: string; signal: AbortSignal },
  ) => Promise<Response>;
  resolvePayloadRef?: (ref: PanelPayloadRef, signal: AbortSignal) => Promise<Record<string, unknown> | null>;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
}

export interface PanelStreamCallbacks {
  onStatus: (status: PanelStreamStatus, detail?: string) => void;
  onSnapshot: (snapshot: PanelSnapshotResponse) => void;
  onEvent: (event: PanelEvent) => void;
  onGone: () => void;
}

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise<void>((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = (): void => {
      clearTimeout(timer);
      resolve();
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function parseJsonObject(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

export interface PanelStreamController {
  start: () => void;
  reloadSnapshot: () => void;
  stop: () => void;
}

export function createPanelStreamController(
  target: { topicKey: string; pluginId: string; panelId: string; turnKey?: string },
  deps: PanelStreamDeps,
  cb: PanelStreamCallbacks,
): PanelStreamController {
  const sleepFn = deps.sleep ?? defaultSleep;
  let ac: AbortController | null = null;
  let running = false;
  let mode: 'sse' | 'long_poll' = 'long_poll';
  let cursor = 0;
  let hasSnapshot = false;
  let forceSnapshot = true;

  const hydrateEvent = async (ev: PanelEvent, signal: AbortSignal): Promise<PanelEvent> => {
    if (ev.payload || !ev.payload_ref || !deps.resolvePayloadRef) return ev;
    try {
      const payload = await deps.resolvePayloadRef(ev.payload_ref, signal);
      if (payload) return { ...ev, payload };
    } catch {
      /* 大载荷拉取受阻时保留原事件元信息，由面板决定降级展示 */
    }
    return ev;
  };

  const loadSnapshot = async (signal: AbortSignal): Promise<'ok' | 'gone' | 'unauthorized' | 'error'> => {
    if (!hasSnapshot) cb.onStatus('connecting');
    const res = await deps.fetchSnapshot(target.topicKey, target.pluginId, target.panelId, {
      turn: target.turnKey,
      limit: PANEL_SNAPSHOT_EVENTS,
      signal,
    });
    if (signal.aborted) return 'ok';
    if (res.kind === 'unauthorized') {
      cb.onStatus('unauthorized', '登录状态已过期，请刷新页面重新登录');
      return 'unauthorized';
    }
    if (res.kind === 'gone') {
      cb.onStatus('gone');
      cb.onGone();
      return 'gone';
    }
    if (!res.snapshot || !Array.isArray(res.snapshot.events) || !Number.isSafeInteger(res.snapshot.last_seq) || res.snapshot.last_seq < 0) {
      throw new Error('面板快照缺少合法的 events 或 last_seq');
    }
    const hydrated: PanelEvent[] = [];
    let maxEventSeq = 0;
    for (const ev of res.snapshot.events) {
      if (signal.aborted) return 'ok';
      const readyEv: PanelEvent = await hydrateEvent(ev, signal);
      if (signal.aborted) return 'ok';
      if (typeof readyEv.seq === 'number' && Number.isSafeInteger(readyEv.seq) && readyEv.seq > maxEventSeq) {
        maxEventSeq = readyEv.seq;
      }
      hydrated.push(readyEv);
    }
    if (signal.aborted) return 'ok';
    const snap: PanelSnapshotResponse = { ...res.snapshot, events: hydrated };
    cursor = Math.max(snap.last_seq, maxEventSeq);
    // 只有首次拿到快照或服务端明确切模式时才采用 stream_mode；若 SSE 已降级到 long_poll，保留降级状态
    if (!hasSnapshot) {
      mode = snap.stream_mode === 'sse' ? 'sse' : 'long_poll';
    }
    hasSnapshot = true;
    forceSnapshot = false;
    cb.onSnapshot(snap);
    cb.onStatus(mode === 'sse' ? 'live_sse' : 'live_poll');
    return 'ok';
  };

  const runSseOnce = async (
    signal: AbortSignal,
  ): Promise<{
    outcome: 'continue' | 'fallback' | 'reset' | 'gone' | 'unauthorized' | 'retry';
    delivered: number;
    elapsedMs: number;
    retryMs?: number;
  }> => {
    const startedAt: number = Date.now();
    const res = await deps.openStream(target.topicKey, target.pluginId, target.panelId, {
      afterSeq: cursor,
      turn: target.turnKey,
      lastEventId: cursor > 0 ? String(cursor) : undefined,
      signal,
    });
    const elapsed = (): number => Math.max(0, Date.now() - startedAt);
    if (signal.aborted) return { outcome: 'continue', delivered: 0, elapsedMs: elapsed() };
    if (res.status === 401) {
      cb.onStatus('unauthorized', '登录状态已过期，请刷新页面重新登录');
      return { outcome: 'unauthorized', delivered: 0, elapsedMs: elapsed() };
    }
    if (res.status === 404) {
      cb.onStatus('gone');
      cb.onGone();
      return { outcome: 'gone', delivered: 0, elapsedMs: elapsed() };
    }
    if (res.status === 409) {
      let body: Record<string, unknown> | null = null;
      try {
        body = parseJsonObject(await res.text());
      } catch {
        body = null;
      }
      if (signal.aborted) return { outcome: 'continue', delivered: 0, elapsedMs: elapsed() };
      if (!body || body.fallback === 'long_poll') return { outcome: 'fallback', delivered: 0, elapsedMs: elapsed() };
      return { outcome: 'retry', delivered: 0, elapsedMs: elapsed() };
    }
    if (!res.ok || !res.body) return { outcome: 'retry', delivered: 0, elapsedMs: elapsed() };

    cb.onStatus('live_sse');
    const state: { outcome: 'continue' | 'fallback' | 'reset' | 'gone'; retryMs?: number } = { outcome: 'continue' };
    const queue: PanelEvent[] = [];
    let delivered = 0;
    const parser = createSseParser(
      (frame: SseFrame) => {
        if (frame.event === 'gone') {
          state.outcome = 'gone';
          return;
        }
        if (frame.event === 'reset') {
          state.outcome = 'reset';
          return;
        }
        if (frame.event === 'fallback') {
          state.outcome = 'fallback';
          return;
        }
        if (frame.event === 'panel_event') {
          const obj = parseJsonObject(frame.data);
          if (obj && typeof obj.seq === 'number' && Number.isSafeInteger(obj.seq)) {
            queue.push(obj as unknown as PanelEvent);
          }
        }
      },
      (retryMs: number) => {
        state.retryMs = retryMs;
      },
    );

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    try {
      while (!signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        if (value) parser.push(decoder.decode(value, { stream: true }));
        while (queue.length > 0 && !signal.aborted) {
          const ev = queue.shift();
          if (!ev || ev.seq <= cursor) continue;
          const readyEv = await hydrateEvent(ev, signal);
          if (signal.aborted) break;
          cursor = Math.max(cursor, readyEv.seq);
          delivered += 1;
          cb.onEvent(readyEv);
        }
        if (state.outcome !== 'continue') {
          await reader.cancel().catch(() => undefined);
          break;
        }
      }
      if (!signal.aborted) {
        parser.push(decoder.decode());
        parser.finish();
        while (queue.length > 0 && !signal.aborted) {
          const ev = queue.shift();
          if (!ev || ev.seq <= cursor) continue;
          const readyEv = await hydrateEvent(ev, signal);
          if (signal.aborted) break;
          cursor = Math.max(cursor, readyEv.seq);
          delivered += 1;
          cb.onEvent(readyEv);
        }
      }
    } finally {
      reader.releaseLock();
    }

    if (signal.aborted) return { outcome: 'continue', delivered, elapsedMs: elapsed(), retryMs: state.retryMs };
    if (state.outcome === 'gone') {
      cb.onStatus('gone');
      cb.onGone();
    }
    return { outcome: state.outcome, delivered, elapsedMs: elapsed(), retryMs: state.retryMs };
  };

  const runLoop = async (signal: AbortSignal): Promise<void> => {
    let errAttempt = 0;
    let pollThrottleAttempt = 0;
    let resetAttempt = 0;
    let sseRetryFloorMs = 0;
    while (!signal.aborted && running) {
      try {
        if (forceSnapshot || !hasSnapshot) {
          const snapRes = await loadSnapshot(signal);
          if (signal.aborted || snapRes === 'gone' || snapRes === 'unauthorized') return;
          errAttempt = 0;
        }
        if (mode === 'sse') {
          const step = await runSseOnce(signal);
          if (step.retryMs !== undefined) sseRetryFloorMs = step.retryMs;
          if (signal.aborted || step.outcome === 'gone' || step.outcome === 'unauthorized') return;
          if (step.outcome === 'fallback') {
            mode = 'long_poll';
            errAttempt = 0;
            pollThrottleAttempt = 0;
            resetAttempt = 0;
            cb.onStatus('live_poll');
            continue;
          }
          if (step.outcome === 'reset') {
            forceSnapshot = true;
            errAttempt = 0;
            if (resetAttempt > 0) {
              cb.onStatus('reconnecting');
              await sleepFn(panelBackoffWithJitterMs(resetAttempt - 1, sseRetryFloorMs), signal);
            }
            resetAttempt += 1;
            continue;
          }
          if (step.outcome === 'continue') {
            if (step.delivered > 0) resetAttempt = 0;
            if (step.delivered === 0 && step.elapsedMs < SSE_SHORT_MS) {
              cb.onStatus('reconnecting');
              await sleepFn(panelBackoffWithJitterMs(errAttempt, sseRetryFloorMs), signal);
              errAttempt += 1;
              continue;
            }
            if (sseRetryFloorMs > 0) {
              cb.onStatus('reconnecting');
              await sleepFn(panelBackoffWithJitterMs(0, sseRetryFloorMs), signal);
            }
            errAttempt = 0;
            continue;
          }
          // step.outcome === 'retry'
          cb.onStatus('reconnecting');
          await sleepFn(panelBackoffWithJitterMs(errAttempt, sseRetryFloorMs), signal);
          errAttempt += 1;
          continue;
        }

        // long_poll 模式：游标只随实际送达的事件推进，且整段响应校验与处理完成后才清零 errAttempt
        const pollStartedAt: number = Date.now();
        const res = await deps.fetchEvents(target.topicKey, target.pluginId, target.panelId, {
          afterSeq: cursor,
          turn: target.turnKey,
          wait: PANEL_POLL_WAIT_SECONDS,
          limit: PANEL_POLL_EVENTS,
          signal,
        });
        const pollElapsedMs: number = Math.max(0, Date.now() - pollStartedAt);
        if (signal.aborted) return;
        if (res.kind === 'unauthorized') {
          cb.onStatus('unauthorized', '登录状态已过期，请刷新页面重新登录');
          return;
        }
        if (res.kind === 'gone') {
          cb.onStatus('gone');
          cb.onGone();
          return;
        }
        if (!res.poll || !Array.isArray(res.poll.events) || !Number.isSafeInteger(res.poll.last_seq) || res.poll.last_seq < 0) {
          throw new Error('面板轮询响应缺少合法的 events 或 last_seq');
        }
        if (res.poll.reset) {
          forceSnapshot = true;
          pollThrottleAttempt = 0;
          errAttempt = 0;
          if (resetAttempt > 0) {
            cb.onStatus('reconnecting');
            await sleepFn(panelBackoffWithJitterMs(resetAttempt - 1), signal);
          }
          resetAttempt += 1;
          continue;
        }
        cb.onStatus('live_poll');
        let delivered = 0;
        for (const ev of res.poll.events) {
          if (signal.aborted) return;
          if (ev.seq <= cursor) continue;
          const readyEv = await hydrateEvent(ev, signal);
          if (signal.aborted) return;
          cursor = Math.max(cursor, readyEv.seq);
          delivered += 1;
          cb.onEvent(readyEv);
        }
        errAttempt = 0;
        if (delivered > 0) {
          resetAttempt = 0;
          pollThrottleAttempt = 0;
        } else if (res.poll.waited === false || pollElapsedMs < POLL_FAST_EMPTY_MS) {
          await sleepFn(panelBackoffWithJitterMs(pollThrottleAttempt), signal);
          pollThrottleAttempt += 1;
        } else {
          resetAttempt = 0;
          pollThrottleAttempt = 0;
        }
      } catch (e) {
        if (signal.aborted) return;
        const msg: string = e instanceof Error ? e.message : String(e ?? '');
        if (!hasSnapshot) {
          cb.onStatus('error', msg);
          return;
        }
        cb.onStatus('reconnecting', msg);
        await sleepFn(panelBackoffWithJitterMs(errAttempt, mode === 'sse' ? sseRetryFloorMs : 0), signal);
        errAttempt += 1;
      }
    }
  };

  return {
    start(): void {
      if (running) return;
      running = true;
      ac = new AbortController();
      void runLoop(ac.signal);
    },
    reloadSnapshot(): void {
      forceSnapshot = true;
      if (!running) {
        running = true;
        ac = new AbortController();
        void runLoop(ac.signal);
        return;
      }
      ac?.abort();
      ac = new AbortController();
      void runLoop(ac.signal);
    },
    stop(): void {
      running = false;
      ac?.abort();
      ac = null;
    },
  };
}
