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

export type PanelStreamStatus = 'connecting' | 'live_sse' | 'live_poll' | 'reconnecting' | 'gone' | 'error';

export interface SseFrame {
  id: string;
  event: string;
  data: string;
}

/** 增量 SSE 帧解析器：兼容 LF/CRLF、多行 data:、id:、event: 与注释保活行 */
export function createSseParser(onFrame: (frame: SseFrame) => void): {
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
  | { kind: 'gone' };

export type PanelEventsFetchResult =
  | { kind: 'ok'; poll: PanelEventsPollResponse }
  | { kind: 'gone' };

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

  const loadSnapshot = async (signal: AbortSignal): Promise<'ok' | 'gone' | 'error'> => {
    if (!hasSnapshot) cb.onStatus('connecting');
    const res = await deps.fetchSnapshot(target.topicKey, target.pluginId, target.panelId, {
      turn: target.turnKey,
      limit: PANEL_SNAPSHOT_EVENTS,
      signal,
    });
    if (signal.aborted) return 'ok';
    if (res.kind === 'gone') {
      cb.onStatus('gone');
      cb.onGone();
      return 'gone';
    }
    const hydrated: PanelEvent[] = [];
    for (const ev of res.snapshot.events) {
      if (signal.aborted) return 'ok';
      hydrated.push(await hydrateEvent(ev, signal));
    }
    const snap: PanelSnapshotResponse = { ...res.snapshot, events: hydrated };
    cursor = snap.last_seq;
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

  const runSseOnce = async (signal: AbortSignal): Promise<'continue' | 'fallback' | 'reset' | 'gone' | 'retry'> => {
    const res = await deps.openStream(target.topicKey, target.pluginId, target.panelId, {
      afterSeq: cursor,
      turn: target.turnKey,
      lastEventId: cursor > 0 ? String(cursor) : undefined,
      signal,
    });
    if (signal.aborted) return 'continue';
    if (res.status === 404) {
      cb.onStatus('gone');
      cb.onGone();
      return 'gone';
    }
    if (res.status === 409) {
      let body: Record<string, unknown> | null = null;
      try {
        body = parseJsonObject(await res.text());
      } catch {
        body = null;
      }
      if (!body || body.fallback === 'long_poll') return 'fallback';
      return 'retry';
    }
    if (!res.ok || !res.body) return 'retry';

    cb.onStatus('live_sse');
    const state: { outcome: 'continue' | 'fallback' | 'reset' | 'gone' } = { outcome: 'continue' };
    const queue: PanelEvent[] = [];
    const parser = createSseParser((frame: SseFrame) => {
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
    });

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
          cb.onEvent(readyEv);
        }
      }
    } finally {
      reader.releaseLock();
    }

    if (state.outcome === 'gone') {
      cb.onStatus('gone');
      cb.onGone();
    }
    return state.outcome;
  };

  const runLoop = async (signal: AbortSignal): Promise<void> => {
    let errAttempt = 0;
    let pollThrottleAttempt = 0;
    while (!signal.aborted && running) {
      try {
        if (forceSnapshot || !hasSnapshot) {
          const snapRes = await loadSnapshot(signal);
          if (signal.aborted || snapRes === 'gone') return;
          errAttempt = 0;
        }
        if (mode === 'sse') {
          const step = await runSseOnce(signal);
          if (signal.aborted || step === 'gone') return;
          if (step === 'fallback') {
            mode = 'long_poll';
            errAttempt = 0;
            pollThrottleAttempt = 0;
            cb.onStatus('live_poll');
            continue;
          }
          if (step === 'reset') {
            forceSnapshot = true;
            errAttempt = 0;
            continue;
          }
          if (step === 'continue') {
            errAttempt = 0;
            continue;
          }
          // step === 'retry'
          cb.onStatus('reconnecting');
          await sleepFn(panelBackoffMs(errAttempt), signal);
          errAttempt += 1;
          continue;
        }

        // long_poll 模式
        const res = await deps.fetchEvents(target.topicKey, target.pluginId, target.panelId, {
          afterSeq: cursor,
          turn: target.turnKey,
          wait: PANEL_POLL_WAIT_SECONDS,
          limit: PANEL_POLL_EVENTS,
          signal,
        });
        if (signal.aborted) return;
        if (res.kind === 'gone') {
          cb.onStatus('gone');
          cb.onGone();
          return;
        }
        errAttempt = 0;
        if (res.poll.reset) {
          forceSnapshot = true;
          pollThrottleAttempt = 0;
          continue;
        }
        cb.onStatus('live_poll');
        for (const ev of res.poll.events) {
          if (signal.aborted) return;
          if (ev.seq <= cursor) continue;
          const readyEv = await hydrateEvent(ev, signal);
          if (signal.aborted) return;
          cursor = Math.max(cursor, readyEv.seq);
          cb.onEvent(readyEv);
        }
        if (res.poll.last_seq > cursor) {
          cursor = res.poll.last_seq;
        }
        if (res.poll.waited === false && res.poll.events.length === 0) {
          await sleepFn(panelBackoffMs(pollThrottleAttempt), signal);
          pollThrottleAttempt += 1;
        } else {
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
        await sleepFn(panelBackoffMs(errAttempt), signal);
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
