/**
 * 单条 /api/v1/ws 双向增量客户端：
 * - 四层游标握手与单调去重重放（generation + after_seq + after_step_seq）；
 * - 频道引用计数订阅与断线重连自动重放；
 * - hub_restarting 宽限期静默重连（顶部不闪红）；
 * - resync_required 3 次防风暴退避与熔断（切手动刷新态，防止打爆 /api/v1/bootstrap）。
 */
import {
  WS_CLOSE_GOING_AWAY,
  WS_CLOSE_REPLACED,
  WS_CLOSE_SLOW_CONSUMER,
  WS_CLOSE_SSO_EXPIRED,
  WS_PATH,
  type WsClientFrame,
  type WsResyncReason,
  type WsServerFrame,
} from '@v2/shared';

export const MAX_RESYNC_ATTEMPTS = 3;
export const DEFAULT_PING_MS = 25_000;
export const DEFAULT_IDLE_TIMEOUT_MS = 60_000;
export const DEFAULT_STABLE_WINDOW_MS = 5_000;

export type WsConnState =
  | 'idle'
  | 'connecting'
  | 'live'
  | 'reconnecting'
  | 'grace'
  | 'resyncing'
  | 'halted'
  | 'offline';

export interface WsCursor {
  generation: string;
  afterSeq: number;
}

export interface WsHaltedInfo {
  attempts: number;
  lastReason: WsResyncReason;
  lastError?: string;
}

export interface WsSubscriptionOptions {
  afterStepSeq?: number;
  foldWork?: boolean;
}

interface SubRecord {
  refs: number;
  afterStepSeq?: number;
  foldWork?: boolean;
}

export interface HubWsClientOptions {
  url?: string;
  clientRev?: string;
  pingIntervalMs?: number;
  idleTimeoutMs?: number;
  reconnectBaseMs?: number;
  reconnectMaxMs?: number;
  resyncBaseMs?: number;
  stableWindowMs?: number;
  onStateChange?: (state: WsConnState, meta: { graceUntil: number; attempts: number; error?: string }) => void;
  onHelloOk?: (frame: Extract<WsServerFrame, { t: 'hello_ok' }>) => void;
  onDelta?: (frame: Extract<WsServerFrame, { t: 'delta' }>) => void;
  onTurnLive?: (frame: Extract<WsServerFrame, { t: 'turn_live' }>) => void;
  onTurnStep?: (frame: Extract<WsServerFrame, { t: 'turn_step' }>) => void;
  onResync: (reason: WsResyncReason | 'manual') => Promise<WsCursor>;
  onHalted?: (info: WsHaltedInfo) => void;
  onAuthExpired?: () => void;
  onReplaced?: () => void;
}

function defaultWsUrl(): string {
  if (typeof window === 'undefined' || !window.location) return WS_PATH;
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}${WS_PATH}`;
}

export class HubWsClient {
  private readonly opts: HubWsClientOptions;
  private readonly url: string;
  private readonly clientRev: string;
  private readonly pingIntervalMs: number;
  private readonly idleTimeoutMs: number;
  private readonly reconnectBaseMs: number;
  private readonly reconnectMaxMs: number;
  private readonly resyncBaseMs: number;
  private readonly stableWindowMs: number;

  private ws: WebSocket | null = null;
  private state: WsConnState = 'idle';
  private stopped = true;
  private generation = '';
  private afterSeq = 0;
  private headSeq = 0;
  private graceUntil = 0;
  private reconnectAttempts = 0;
  private resyncAttempts = 0;
  private resyncInFlight = false;
  private pendingResyncReason: WsResyncReason | null = null;
  private lastResyncReason: WsResyncReason = 'cursor_expired';
  private lastError: string | undefined;

  private readonly subs = new Map<string, SubRecord>();
  private readonly jobStepSeqs = new Map<string, number>();

  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private resyncTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private stableTimer: ReturnType<typeof setTimeout> | null = null;
  private lastInboundAt = 0;

  constructor(opts: HubWsClientOptions) {
    this.opts = opts;
    this.url = opts.url ?? defaultWsUrl();
    this.clientRev = opts.clientRev ?? 'v2';
    this.pingIntervalMs = opts.pingIntervalMs ?? DEFAULT_PING_MS;
    this.idleTimeoutMs = opts.idleTimeoutMs ?? DEFAULT_IDLE_TIMEOUT_MS;
    this.reconnectBaseMs = opts.reconnectBaseMs ?? 500;
    this.reconnectMaxMs = opts.reconnectMaxMs ?? 15_000;
    this.resyncBaseMs = opts.resyncBaseMs ?? 1_000;
    this.stableWindowMs = opts.stableWindowMs ?? DEFAULT_STABLE_WINDOW_MS;
  }

  getState(): WsConnState {
    return this.state;
  }

  getCursor(): WsCursor {
    return { generation: this.generation, afterSeq: this.afterSeq };
  }

  getResyncAttempts(): number {
    return this.resyncAttempts;
  }

  setCursor(cursor: WsCursor): void {
    this.generation = cursor.generation;
    this.afterSeq = Math.max(0, Math.trunc(cursor.afterSeq));
  }

  start(initialCursor?: WsCursor): void {
    if (initialCursor) this.setCursor(initialCursor);
    this.stopped = false;
    this.lastError = undefined;
    if (this.state === 'halted') {
      this.resyncAttempts = 0;
    }
    this.openSocket();
  }

  stop(): void {
    this.stopped = true;
    this.clearTimers();
    this.closeCurrentSocket();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.setState('idle');
  }

  /** 用户点击手动刷新横幅：重置 3 次熔断计数器并执行一次干净的重同步与重连。 */
  async manualResync(): Promise<void> {
    this.stopped = false;
    this.clearTimers();
    this.closeCurrentSocket();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.resyncAttempts = 0;
    this.reconnectAttempts = 0;
    this.lastError = undefined;
    this.setState('resyncing');
    try {
      const next = await this.opts.onResync('manual');
      if (this.stopped) return;
      this.setCursor(next);
      this.openSocket();
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      this.lastError = message;
      this.resyncAttempts = 1;
      this.setState('reconnecting');
      this.scheduleReconnect();
    }
  }

  subscribe(channel: string, opts: WsSubscriptionOptions = {}): () => void {
    const prev = this.subs.get(channel);
    if (prev) {
      prev.refs += 1;
      if (opts.afterStepSeq !== undefined) prev.afterStepSeq = opts.afterStepSeq;
      if (opts.foldWork !== undefined) prev.foldWork = opts.foldWork;
    } else {
      const record: SubRecord = {
        refs: 1,
        afterStepSeq: opts.afterStepSeq,
        foldWork: opts.foldWork,
      };
      this.subs.set(channel, record);
      if (this.state === 'live') {
        this.sendSubFrame(channel, record);
      }
    }
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.unsubscribe(channel);
    };
  }

  unsubscribe(channel: string): void {
    const prev = this.subs.get(channel);
    if (!prev) return;
    prev.refs -= 1;
    if (prev.refs <= 0) {
      this.subs.delete(channel);
      if (this.state === 'live') {
        this.send({ t: 'unsub', channel });
      }
    }
  }

  private setState(next: WsConnState): void {
    if (this.state === next) return;
    this.state = next;
    this.opts.onStateChange?.(next, {
      graceUntil: this.graceUntil,
      attempts: this.resyncAttempts,
      error: this.lastError,
    });
  }

  private clearTimers(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.resyncTimer !== null) {
      clearTimeout(this.resyncTimer);
      this.resyncTimer = null;
    }
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.stableTimer !== null) {
      clearTimeout(this.stableTimer);
      this.stableTimer = null;
    }
  }

  private closeCurrentSocket(): void {
    const sock = this.ws;
    if (!sock) return;
    this.ws = null;
    sock.onopen = null;
    sock.onmessage = null;
    sock.onerror = null;
    sock.onclose = null;
    try {
      sock.close();
    } catch {
      /* ignore close errors on closing socket */
    }
  }

  private openSocket(): void {
    if (this.stopped || this.state === 'halted') return;
    this.closeCurrentSocket();
    if (this.state !== 'grace') {
      this.setState(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting');
    }

    const WebSocketCtor = globalThis.WebSocket;
    if (typeof WebSocketCtor !== 'function') {
      this.lastError = '当前环境不支持 WebSocket';
      this.setState('offline');
      return;
    }

    const sock = new WebSocketCtor(this.url);
    this.ws = sock;

    sock.onopen = () => {
      if (this.ws !== sock || this.stopped) return;
      this.lastInboundAt = Date.now();
      this.startHeartbeat(sock);
      this.send({
        t: 'hello',
        generation: this.generation,
        after_seq: this.afterSeq,
        client_rev: this.clientRev,
        subscriptions: Array.from(this.subs.keys()),
      });
    };

    sock.onmessage = (event: MessageEvent) => {
      if (this.ws !== sock || this.stopped) return;
      this.lastInboundAt = Date.now();
      this.handleRawMessage(event.data);
    };

    sock.onerror = () => {
      /* onclose follows immediately and drives reconnection */
    };

    sock.onclose = (event: CloseEvent) => {
      if (this.ws !== sock) return;
      this.ws = null;
      this.stopHeartbeat();
      if (this.stopped || this.state === 'halted' || this.resyncInFlight || this.resyncTimer !== null) {
        return;
      }
      this.handleClose(event.code);
    };
  }

  private startHeartbeat(sock: WebSocket): void {
    this.stopHeartbeat();
    this.pingTimer = setInterval(() => {
      if (this.ws !== sock || this.stopped) return;
      if (Date.now() - this.lastInboundAt >= this.idleTimeoutMs) {
        try {
          sock.close();
        } catch {
          /* ignore */
        }
        return;
      }
      this.send({ t: 'ping', ts: Date.now() });
    }, this.pingIntervalMs);
  }

  private stopHeartbeat(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private send(frame: WsClientFrame): void {
    const sock = this.ws;
    if (!sock || sock.readyState !== 1) return;
    sock.send(JSON.stringify(frame));
  }

  private sendSubFrame(channel: string, record: SubRecord): void {
    const frame: Extract<WsClientFrame, { t: 'sub' }> = { t: 'sub', channel };
    if (record.afterStepSeq !== undefined) frame.after_step_seq = record.afterStepSeq;
    if (record.foldWork !== undefined) frame.fold_work = record.foldWork;
    this.send(frame);
  }

  private handleRawMessage(raw: unknown): void {
    if (typeof raw !== 'string') return;
    let frame: WsServerFrame;
    try {
      frame = JSON.parse(raw) as WsServerFrame;
    } catch {
      return;
    }
    if (!frame || typeof frame !== 'object' || typeof frame.t !== 'string') return;

    switch (frame.t) {
      case 'hello_ok': {
        this.generation = frame.generation;
        this.headSeq = frame.head_seq;
        this.reconnectAttempts = 0;
        this.graceUntil = 0;
        this.lastError = undefined;
        this.setState('live');
        this.opts.onHelloOk?.(frame);
        for (const [channel, record] of this.subs.entries()) {
          this.sendSubFrame(channel, record);
        }
        this.armStableReset();
        break;
      }
      case 'resync_required': {
        this.disarmStableReset();
        this.triggerResync(frame.reason);
        break;
      }
      case 'delta': {
        if (this.generation && frame.generation !== this.generation) {
          this.disarmStableReset();
          this.triggerResync('generation_changed');
          return;
        }
        if (frame.seq <= this.afterSeq) {
          return;
        }
        this.generation = frame.generation;
        this.afterSeq = frame.seq;
        if (frame.seq > this.headSeq) this.headSeq = frame.seq;
        if (this.resyncAttempts > 0 && this.afterSeq >= this.headSeq) {
          this.resyncAttempts = 0;
        }
        this.opts.onDelta?.(frame);
        break;
      }
      case 'turn_live': {
        this.opts.onTurnLive?.(frame);
        break;
      }
      case 'turn_step': {
        const prev = this.jobStepSeqs.get(frame.job_key) ?? 0;
        if (frame.step_seq > prev) {
          this.jobStepSeqs.set(frame.job_key, frame.step_seq);
        }
        this.opts.onTurnStep?.(frame);
        break;
      }
      case 'hub_restarting': {
        const graceMs = Math.max(1, frame.grace_seconds) * 1000;
        this.graceUntil = Date.now() + graceMs;
        this.setState('grace');
        break;
      }
      case 'ping': {
        this.send({ t: 'pong', ts: frame.ts });
        break;
      }
      case 'pong': {
        break;
      }
    }
  }

  private armStableReset(): void {
    this.disarmStableReset();
    if (this.resyncAttempts === 0) return;
    if (this.stableWindowMs <= 0) {
      this.resyncAttempts = 0;
      return;
    }
    this.stableTimer = setTimeout(() => {
      this.stableTimer = null;
      if (this.state === 'live') {
        this.resyncAttempts = 0;
      }
    }, this.stableWindowMs);
  }

  private disarmStableReset(): void {
    if (this.stableTimer !== null) {
      clearTimeout(this.stableTimer);
      this.stableTimer = null;
    }
  }

  private handleClose(code: number): void {
    if (code === WS_CLOSE_SSO_EXPIRED) {
      this.lastError = '登录已过期，请重新登录';
      this.setState('offline');
      this.opts.onAuthExpired?.();
      return;
    }
    if (code === WS_CLOSE_REPLACED) {
      this.lastError = '连接已被新会话接管';
      this.setState('offline');
      this.opts.onReplaced?.();
      return;
    }
    if (code === WS_CLOSE_SLOW_CONSUMER) {
      this.triggerResync('slow_consumer');
      return;
    }
    if (code === WS_CLOSE_GOING_AWAY && this.graceUntil > Date.now()) {
      this.setState('grace');
      this.scheduleReconnect();
      return;
    }
    if (this.graceUntil > Date.now()) {
      this.setState('grace');
    } else {
      this.setState('reconnecting');
    }
    this.scheduleReconnect();
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.state === 'halted' || this.reconnectTimer !== null) return;
    const exp = Math.min(this.reconnectAttempts, 6);
    const delay = Math.min(this.reconnectMaxMs, this.reconnectBaseMs * Math.pow(2, exp));
    this.reconnectAttempts += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (this.graceUntil > 0 && Date.now() >= this.graceUntil) {
        this.graceUntil = 0;
      }
      this.openSocket();
    }, delay);
  }

  /**
   * resync_required 防风暴退避与 3 次熔断：
   * - 最多自动触发 3 次 onResync（/api/v1/bootstrap）；
   * - 若连续 3 次失败或连续 3 次重同步后仍无法恢复稳定 hello_ok，立即熔断切 halted 态。
   */
  private triggerResync(reason: WsResyncReason): void {
    if (this.stopped || this.state === 'halted') return;
    this.lastResyncReason = reason;

    if (this.resyncInFlight || this.resyncTimer !== null) {
      this.pendingResyncReason = reason;
      return;
    }

    if (this.resyncAttempts >= MAX_RESYNC_ATTEMPTS) {
      this.haltResync();
      return;
    }

    this.closeCurrentSocket();
    this.stopHeartbeat();
    this.setState('resyncing');

    const attemptIndex = this.resyncAttempts;
    const delay = attemptIndex === 0 ? 0 : this.resyncBaseMs * Math.pow(2, attemptIndex - 1);

    const run = async (): Promise<void> => {
      if (this.stopped || this.state === 'halted') return;
      this.resyncInFlight = true;
      this.resyncAttempts += 1;
      try {
        const nextCursor = await this.opts.onResync(reason);
        this.resyncInFlight = false;
        if (this.stopped) return;
        this.setCursor(nextCursor);
        this.lastError = undefined;
        const queued = this.pendingResyncReason;
        this.pendingResyncReason = null;
        if (queued) {
          this.triggerResync(queued);
          return;
        }
        this.openSocket();
      } catch (err) {
        this.resyncInFlight = false;
        if (this.stopped) return;
        this.lastError = err instanceof Error ? err.message : String(err);
        this.pendingResyncReason = null;
        if (this.resyncAttempts >= MAX_RESYNC_ATTEMPTS) {
          this.haltResync();
          return;
        }
        this.triggerResync(reason);
      }
    };

    if (delay === 0) {
      void run();
    } else {
      this.resyncTimer = setTimeout(() => {
        this.resyncTimer = null;
        void run();
      }, delay);
    }
  }

  private haltResync(): void {
    this.clearTimers();
    this.closeCurrentSocket();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.setState('halted');
    this.opts.onHalted?.({
      attempts: this.resyncAttempts,
      lastReason: this.lastResyncReason,
      lastError: this.lastError,
    });
  }
}
