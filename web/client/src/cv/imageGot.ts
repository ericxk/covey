/** 取一张图的结果与缓存池（TurnImages.tsx）。
 *  - 只有真过期才是 gone：服务端推来 gone（消息之后 90 天），或网页回 410。
 *  - 网页上没有（404）是 missing，网络、文件存储这会儿取不到（429/503/5xx）是 failed：两种都写“没加载出来”、按退避稍后再取。
 *  - 图片 blob 地址按引用计数 + LRU 管理：仍挂在页面上的图绝不被容量淘汰吊销，限制同时拉取并发数并在 429/503 时遵守 Retry-After。 */
export type Got = { url: string } | 'gone' | 'missing' | 'failed';

/** 没取到时过多久自己再取（毫秒），取完这几次还不行就等用户点“再试一次” */
export const RETRY_MS: readonly number[] = [2000, 6000, 20000];

const RETRY_AFTER_MIN_MS = 500;
const RETRY_AFTER_MAX_MS = 60_000;

/** 取图失败的 HTTP 状态 → 结果：410 过期，404 网页上没有，其余（网络断、429、503、5xx）这会儿取不到 */
export function gotOf(status: number | undefined): Got {
  if (status === 410) return 'gone';
  if (status === 404) return 'missing';
  return 'failed';
}

/** 没加载出来（missing、failed）：显示“没加载出来”，能再试 */
export const notLoaded = (g: Got | null): boolean => g === 'missing' || g === 'failed';

/** 这个结果要不要记住（整页共用一份）：取到的和真过期的记住；没有、取不到的不记，下次再取 */
export const keep = (g: Got): boolean => typeof g === 'object' || g === 'gone';

/** 解析响应头里的 Retry-After（支持秒数或 HTTP 日期），无效时回退到默认等待时长 */
export function retryAfterMs(
  headers: Record<string, unknown> | undefined,
  fallbackMs: number,
  nowMs: number = Date.now(),
): number {
  if (!headers) return fallbackMs;
  const raw = headers['retry-after'] ?? headers['Retry-After'];
  if (raw === undefined || raw === null) return fallbackMs;
  const text = String(Array.isArray(raw) ? raw[0] : raw).trim();
  if (!text) return fallbackMs;
  if (/^\d+(?:\.\d+)?$/u.test(text)) {
    const ms = Math.round(Number(text) * 1000);
    if (Number.isFinite(ms)) return Math.min(RETRY_AFTER_MAX_MS, Math.max(RETRY_AFTER_MIN_MS, ms));
  }
  const ts = Date.parse(text);
  if (Number.isFinite(ts)) {
    return Math.min(RETRY_AFTER_MAX_MS, Math.max(RETRY_AFTER_MIN_MS, ts - nowMs));
  }
  return fallbackMs;
}

export interface ImageFetchResult {
  got: Got;
  retryAfterMs?: number;
}

export interface ImagePoolOptions<Args extends unknown[]> {
  limit?: number;
  maxConcurrent?: number;
  fetchImage: (...args: Args) => Promise<ImageFetchResult>;
  revoke: (url: string) => void;
}

interface PoolEntry {
  key: string;
  refs: number;
  queued: boolean;
  evicted: boolean;
  url?: string;
  promise: Promise<ImageFetchResult>;
  cancelQueued?: () => void;
}

export interface ImagePool<Args extends unknown[]> {
  acquire: (key: string, ...args: Args) => Promise<ImageFetchResult>;
  release: (key: string) => void;
  invalidate: (key: string, badUrl?: string) => void;
  stats: () => { size: number; active: number; queued: number; inFlight: number };
}

/** 带引用计数、LRU 淘汰与并发上限的图片缓存池：绝不吊销仍挂载显示的 blob 地址 */
export function createImagePool<Args extends unknown[]>(opts: ImagePoolOptions<Args>): ImagePool<Args> {
  const limit = Math.max(1, opts.limit ?? 300);
  const maxConcurrent = Math.max(1, opts.maxConcurrent ?? 4);
  const entries = new Map<string, PoolEntry>();
  const queue: (() => void)[] = [];
  let inFlight = 0;

  const revokeEntry = (entry: PoolEntry): void => {
    if (!entry.url) return;
    const u = entry.url;
    entry.url = undefined;
    opts.revoke(u);
  };

  const prune = (): void => {
    if (entries.size <= limit) return;
    for (const [k, entry] of entries) {
      if (entries.size <= limit) break;
      if (entry.refs > 0 || entry.queued) continue;
      entries.delete(k);
      entry.evicted = true;
      revokeEntry(entry);
    }
  };

  const pump = (): void => {
    while (inFlight < maxConcurrent && queue.length > 0) {
      const start = queue.shift();
      start?.();
    }
  };

  const acquire = (key: string, ...args: Args): Promise<ImageFetchResult> => {
    const existing = entries.get(key);
    if (existing) {
      existing.refs += 1;
      // 命中缓存挪到 LRU 尾部，避免早先打开但还在看的大图被优先清理
      entries.delete(key);
      entries.set(key, existing);
      return existing.promise;
    }

    let resolveEntry!: (res: ImageFetchResult) => void;
    const promise = new Promise<ImageFetchResult>((resolve) => {
      resolveEntry = resolve;
    });
    const entry: PoolEntry = { key, refs: 1, queued: true, evicted: false, promise };

    const run = (): void => {
      if (!entry.queued) return;
      entry.queued = false;
      if (entry.evicted || entry.refs <= 0) {
        if (entries.get(key) === entry) entries.delete(key);
        resolveEntry({ got: 'failed' });
        return;
      }
      inFlight += 1;
      void opts
        .fetchImage(...args)
        .then((res: ImageFetchResult) => {
          const isCurrent = entries.get(key) === entry && !entry.evicted;
          if (typeof res.got === 'object') {
            if (isCurrent) {
              entry.url = res.got.url;
            } else {
              opts.revoke(res.got.url);
            }
          } else if (!keep(res.got) && isCurrent) {
            entries.delete(key);
          }
          resolveEntry(res);
          prune();
        })
        .catch(() => {
          if (entries.get(key) === entry) entries.delete(key);
          resolveEntry({ got: 'failed' });
        })
        .finally(() => {
          inFlight -= 1;
          pump();
        });
    };

    entry.cancelQueued = () => {
      if (!entry.queued) return;
      entry.queued = false;
      entry.evicted = true;
      const idx = queue.indexOf(run);
      if (idx >= 0) queue.splice(idx, 1);
      if (entries.get(key) === entry) entries.delete(key);
      resolveEntry({ got: 'failed' });
    };

    entries.set(key, entry);
    prune();
    queue.push(run);
    pump();
    return promise;
  };

  const release = (key: string): void => {
    const entry = entries.get(key);
    if (!entry) return;
    entry.refs = Math.max(0, entry.refs - 1);
    if (entry.refs === 0 && entry.queued) {
      entry.cancelQueued?.();
      return;
    }
    prune();
  };

  const invalidate = (key: string, badUrl?: string): void => {
    const entry = entries.get(key);
    if (!entry) return;
    if (badUrl && entry.url && entry.url !== badUrl) return;
    if (entry.queued) {
      entry.cancelQueued?.();
      return;
    }
    entries.delete(key);
    entry.evicted = true;
    revokeEntry(entry);
  };

  const stats = (): { size: number; active: number; queued: number; inFlight: number } => {
    let active = 0;
    for (const entry of entries.values()) {
      if (entry.refs > 0) active += 1;
    }
    return { size: entries.size, active, queued: queue.length, inFlight };
  };

  return { acquire, release, invalidate, stats };
}
