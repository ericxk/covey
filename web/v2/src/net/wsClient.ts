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
import { formatHubErrorMessage, NETWORK_ERROR_ZH } from './hubClient';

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
  botId?: string;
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
  jobKey?: string;
}

interface SubRecord {
  refs: number;
  afterStepSeq?: number;
  foldWork?: boolean;
  jobKey?: string;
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
  onBridge?: (frame: Extract<WsServerFrame, { t: 'bridge' }>) => void;
  onDelta?: (frame: Extract<WsServerFrame, { t: 'delta' }>) => void;
  onTurnLive?: (frame: Extract<WsServerFrame, { t: 'turn_live' }>) => void;
  onTurnStep?: (frame: Extract<WsServerFrame, { t: 'turn_step' }>) => void;
  onResync: (reason: WsResyncReason | 'manual') => Promise<WsCursor>;
  onHalted?: (info: WsHaltedInfo) => void;
  onAuthExpired?: () => void;
  onReplaced?: () => void;
}

export interface NormalReconnectTracker {
  hasSeenLive: boolean;
  pending: boolean;
}

export function createNormalReconnectTracker(
  initialState: WsConnState = 'idle',
): NormalReconnectTracker {
  return {
    hasSeenLive: initialState === 'live',
    pending: false,
  };
}

/**
 * 统一的 WS 普通重连判定器（HubWsClient 与 WorkspaceEngine 共用，避免重复判断）：
 * - 已进入过 live 后经 reconnecting / grace 再次进入 live -> 返回 true（普通重连）；
 * - 经 resyncing 清零待处理重连标记；经 idle 退出后重置会话状态。
 */
export function advanceNormalReconnectTracker(
  tracker: NormalReconnectTracker,
  nextState: WsConnState,
): boolean {
  if (nextState === 'live') {
    const reconnected = tracker.hasSeenLive && tracker.pending;
    tracker.pending = false;
    tracker.hasSeenLive = true;
    return reconnected;
  }
  if (nextState === 'reconnecting' || nextState === 'grace') {
    if (tracker.hasSeenLive) {
      tracker.pending = true;
    }
    return false;
  }
  if (nextState === 'resyncing') {
    tracker.pending = false;
  } else if (nextState === 'idle') {
    tracker.hasSeenLive = false;
    tracker.pending = false;
  }
  return false;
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
  private botId = '';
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
  private opEpoch = 0;
  private readonly reconnectTracker: NormalReconnectTracker = createNormalReconnectTracker('idle');

  private readonly subs = new Map<string, SubRecord>();
  private readonly helloSentSubs = new Set<string>();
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
    return {
      ...(this.botId ? { botId: this.botId } : {}),
      generation: this.generation,
      afterSeq: this.afterSeq,
    };
  }

  getResyncAttempts(): number {
    return this.resyncAttempts;
  }

  getJobStepSeq(jobKey: string): number | undefined {
    return this.jobStepSeqs.get(jobKey);
  }

  setCursor(cursor: WsCursor): void {
    if (cursor.botId !== undefined) {
      this.botId = cursor.botId;
    }
    this.generation = cursor.generation;
    this.afterSeq = Number.isFinite(cursor.afterSeq) ? Math.max(0, Math.trunc(cursor.afterSeq)) : 0;
  }

  start(initialCursor?: WsCursor): void {
    if (initialCursor) this.setCursor(initialCursor);
    this.stopped = false;
    this.opEpoch += 1;
    this.clearTimers();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.lastError = undefined;
    if (this.state === 'halted') {
      this.resyncAttempts = 0;
    }
    this.openSocket();
  }

  stop(): void {
    this.stopped = true;
    this.opEpoch += 1;
    this.clearTimers();
    this.closeCurrentSocket();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.resyncAttempts = 0;
    this.graceUntil = 0;
    this.reconnectAttempts = 0;
    advanceNormalReconnectTracker(this.reconnectTracker, 'idle');
    this.helloSentSubs.clear();
    this.jobStepSeqs.clear();
    this.setState('idle');
  }

  /** 用户点击手动刷新横幅：重置 3 次熔断计数器并执行一次干净的重同步与重连。 */
  async manualResync(): Promise<void> {
    this.stopped = false;
    const epoch = ++this.opEpoch;
    this.clearTimers();
    this.closeCurrentSocket();
    this.helloSentSubs.clear();
    this.resyncInFlight = true;
    this.pendingResyncReason = null;
    advanceNormalReconnectTracker(this.reconnectTracker, 'resyncing');
    this.resyncAttempts = 0;
    this.reconnectAttempts = 0;
    this.graceUntil = 0;
    this.lastError = undefined;
    this.jobStepSeqs.clear();
    this.setState('resyncing');
    try {
      const next = await this.opts.onResync('manual');
      if (this.stopped || this.opEpoch !== epoch) return;
      this.resyncInFlight = false;
      this.setCursor(next);
      this.openSocket();
    } catch (err) {
      if (this.stopped || this.opEpoch !== epoch) return;
      this.resyncInFlight = false;
      const message = formatHubErrorMessage(err, NETWORK_ERROR_ZH);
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
      let changed = false;
      if (opts.afterStepSeq !== undefined && opts.afterStepSeq !== prev.afterStepSeq) {
        prev.afterStepSeq = opts.afterStepSeq;
        changed = true;
      }
      if (opts.foldWork !== undefined && opts.foldWork !== prev.foldWork) {
        prev.foldWork = opts.foldWork;
        changed = true;
      }
      if (opts.jobKey !== undefined && opts.jobKey !== prev.jobKey) {
        if (prev.jobKey) this.jobStepSeqs.delete(prev.jobKey);
        prev.jobKey = opts.jobKey;
        changed = true;
      }
      if (changed && this.state === 'live') {
        this.sendSubFrame(channel, prev);
      }
    } else {
      const record: SubRecord = {
        refs: 1,
        afterStepSeq: opts.afterStepSeq,
        foldWork: opts.foldWork,
        jobKey: opts.jobKey,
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
      this.clearJobStepSeqForChannel(channel, prev);
      if (this.state === 'live') {
        this.send({ t: 'unsub', channel });
      }
    }
  }

  private setState(next: WsConnState): void {
    if (this.state === next) return;
    this.state = next;
    if (next !== 'live') {
      advanceNormalReconnectTracker(this.reconnectTracker, next);
    }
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

    let sock: WebSocket;
    try {
      sock = new WebSocketCtor(this.url);
    } catch (err) {
      this.lastError = formatHubErrorMessage(err, NETWORK_ERROR_ZH);
      this.setState('reconnecting');
      this.scheduleReconnect();
      return;
    }
    this.ws = sock;

    sock.onopen = () => {
      if (this.ws !== sock || this.stopped) return;
      this.lastInboundAt = Date.now();
      this.startHeartbeat(sock);
      const subKeys = Array.from(this.subs.keys());
      this.helloSentSubs.clear();
      for (const ch of subKeys) this.helloSentSubs.add(ch);
      this.send({
        t: 'hello',
        ...(this.botId ? { bot_id: this.botId } : {}),
        generation: this.generation,
        after_seq: this.afterSeq,
        client_rev: this.clientRev,
        subscriptions: subKeys,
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
      this.disarmStableReset();
      this.helloSentSubs.clear();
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
        this.closeCurrentSocket();
        this.stopHeartbeat();
        this.disarmStableReset();
        this.helloSentSubs.clear();
        if (
          !this.stopped &&
          this.state !== 'halted' &&
          !this.resyncInFlight &&
          this.resyncTimer === null
        ) {
          this.handleClose(1006);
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
    try {
      sock.send(JSON.stringify(frame));
    } catch (err) {
      console.warn('[HubWsClient] 发送 WS 帧失败', err);
    }
  }

  private extractJobKeyForChannel(channel: string, record: SubRecord): string | null {
    if (record.jobKey) return record.jobKey;
    if (this.jobStepSeqs.has(channel)) return channel;
    const match = /^(?:turn|job|steps):(.+)$/u.exec(channel);
    return match ? match[1] : null;
  }

  private resolveSubStepSeq(channel: string, record: SubRecord): number | undefined {
    const jobKey = this.extractJobKeyForChannel(channel, record);
    const tracked = jobKey ? this.jobStepSeqs.get(jobKey) : undefined;
    if (record.afterStepSeq !== undefined && tracked !== undefined) {
      return Math.max(record.afterStepSeq, tracked);
    }
    return tracked ?? record.afterStepSeq;
  }

  private clearJobStepSeqForChannel(channel: string, record: SubRecord): void {
    this.jobStepSeqs.delete(channel);
    if (record.jobKey) this.jobStepSeqs.delete(record.jobKey);
    const match = /^(?:turn|job|steps):(.+)$/u.exec(channel);
    if (match) this.jobStepSeqs.delete(match[1]);
  }

  private sendSubFrame(channel: string, record: SubRecord): void {
    const frame: Extract<WsClientFrame, { t: 'sub' }> = { t: 'sub', channel };
    const effectiveStepSeq = this.resolveSubStepSeq(channel, record);
    if (effectiveStepSeq !== undefined) frame.after_step_seq = effectiveStepSeq;
    if (record.foldWork !== undefined) frame.fold_work = record.foldWork;
    this.send(frame);
  }

  private handleRawMessage(raw: unknown): void {
    if (typeof raw !== 'string') return;
    let frame: WsServerFrame;
    try {
      frame = JSON.parse(raw) as WsServerFrame;
    } catch (err) {
      console.warn('[HubWsClient] 忽略格式错误的 WS 帧', err);
      return;
    }
    if (!frame || typeof frame !== 'object' || typeof frame.t !== 'string') return;

    const frameBotId =
      'bot_id' in frame && typeof frame.bot_id === 'string' ? frame.bot_id.trim() : '';
    if (this.botId && frameBotId && frameBotId !== this.botId) {
      if (frame.t === 'hello_ok') {
        this.disarmStableReset();
        this.triggerResync('generation_changed');
      }
      return;
    }

    switch (frame.t) {
      case 'hello_ok': {
        const reconnected = advanceNormalReconnectTracker(this.reconnectTracker, 'live');
        this.generation = frame.generation;
        this.headSeq = frame.head_seq;
        this.reconnectAttempts = 0;
        this.graceUntil = 0;
        this.lastError = undefined;

        // 附录 A6.3：普通重连后旧步骤状态更新不在增量重放缓冲中，必须清空步骤游标，
        // 使订阅从 after_step_seq=0 恢复并由工作区按需从 after_seq=0 重拉步骤。
        if (reconnected) {
          this.jobStepSeqs.clear();
          for (const record of this.subs.values()) {
            if (record.afterStepSeq !== undefined && record.afterStepSeq > 0) {
              record.afterStepSeq = 0;
            }
          }
        }

        for (const sentChannel of this.helloSentSubs) {
          if (!this.subs.has(sentChannel)) {
            this.send({ t: 'unsub', channel: sentChannel });
          }
        }
        for (const [channel, record] of this.subs.entries()) {
          const alreadyInHello = this.helloSentSubs.has(channel);
          const hasExtraOpts =
            this.resolveSubStepSeq(channel, record) !== undefined || record.foldWork !== undefined;
          if (!alreadyInHello || hasExtraOpts) {
            this.sendSubFrame(channel, record);
          }
        }
        this.helloSentSubs.clear();

        this.setState('live');
        this.opts.onHelloOk?.(frame);
        this.armStableReset();
        break;
      }
      case 'resync_required': {
        this.disarmStableReset();
        this.triggerResync(frame.reason);
        break;
      }
      case 'bridge': {
        this.opts.onBridge?.(frame);
        break;
      }
      case 'delta': {
        if (typeof frame.seq !== 'number' || !Number.isFinite(frame.seq)) {
          return;
        }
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
        this.opts.onDelta?.(frame);
        break;
      }
      case 'turn_live': {
        this.opts.onTurnLive?.(frame);
        break;
      }
      case 'turn_step': {
        if (typeof frame.step_seq === 'number' && Number.isFinite(frame.step_seq)) {
          const prev = this.jobStepSeqs.get(frame.job_key) ?? 0;
          if (frame.step_seq > prev) {
            this.jobStepSeqs.set(frame.job_key, frame.step_seq);
          }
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
    const rawDelay = Math.min(this.reconnectMaxMs, this.reconnectBaseMs * Math.pow(2, exp));
    const jitter = 0.8 + Math.random() * 0.4;
    const delay = Math.max(1, Math.round(rawDelay * jitter));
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

    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    advanceNormalReconnectTracker(this.reconnectTracker, 'resyncing');
    this.reconnectAttempts = 0;
    this.disarmStableReset();
    this.closeCurrentSocket();
    this.stopHeartbeat();
    this.helloSentSubs.clear();
    this.setState('resyncing');

    const epoch = ++this.opEpoch;
    const attemptIndex = this.resyncAttempts;
    const delay = attemptIndex === 0 ? 0 : this.resyncBaseMs * Math.pow(2, attemptIndex - 1);

    const run = async (): Promise<void> => {
      if (this.stopped || this.state === 'halted' || this.opEpoch !== epoch) return;
      this.resyncInFlight = true;
      this.resyncAttempts += 1;
      try {
        const nextCursor = await this.opts.onResync(reason);
        if (this.stopped || this.opEpoch !== epoch) return;
        this.resyncInFlight = false;
        if (nextCursor.generation !== this.generation) {
          this.jobStepSeqs.clear();
        }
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
        if (this.stopped || this.opEpoch !== epoch) return;
        this.resyncInFlight = false;
        this.lastError = formatHubErrorMessage(err, NETWORK_ERROR_ZH);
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
    this.opEpoch += 1;
    this.clearTimers();
    this.closeCurrentSocket();
    this.resyncInFlight = false;
    this.pendingResyncReason = null;
    this.graceUntil = 0;
    this.reconnectAttempts = 0;
    this.helloSentSubs.clear();
    this.setState('halted');
    this.opts.onHalted?.({
      attempts: this.resyncAttempts,
      lastReason: this.lastResyncReason,
      lastError: this.lastError,
    });
  }
}
