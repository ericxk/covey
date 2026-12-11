/**
 * 聊天图片专用 blob 拉取与 410/404 过期探测池（不改动主站 TurnImages.tsx）：
 * - 走 /api/images/:id?v=thumb|full 带 CSRF 凭据获取 blob URL；
 * - 显式区分 410 / 404 为 `expired`，不把过期图永久锁死在内存缓存中；
 * - 提供 invalidateImBlob(id) 供 410/404 回退重发 im_media 后立即重拉新图。
 */
import { useEffect, useState } from 'react';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { retryAfterMs } from './imageGot';
import type { ImMediaVariant } from './imChat';

export interface ImBlobState {
  status: 'idle' | 'loading' | 'ok' | 'expired' | 'error';
  url: string | null;
  httpStatus?: number;
  fallbackThumb?: boolean;
}

interface BlobCacheEntry {
  url: string;
  refs: number;
  fallbackThumb?: boolean;
}

interface InflightEntry {
  promise: Promise<{ ok: true; url: string; fallbackThumb?: boolean } | { ok: false; expired: boolean; status?: number; retryMs?: number }>;
}

const MAX_BLOBS = 320;
const FULL_WAIT_S = 5;

const blobCache = new Map<string, BlobCacheEntry>();
const inflight = new Map<string, InflightEntry>();
const listeners = new Map<string, Set<() => void>>();

function cacheKeyOf(id: string, variant: ImMediaVariant): string {
  return `${id}:${variant}`;
}

function notifyKey(key: string): void {
  const subs = listeners.get(key);
  if (!subs) return;
  for (const fn of Array.from(subs)) fn();
}

function evictOverflow(): void {
  if (blobCache.size <= MAX_BLOBS) return;
  for (const [k, entry] of Array.from(blobCache.entries())) {
    if (blobCache.size <= MAX_BLOBS) break;
    if (entry.refs > 0) continue;
    blobCache.delete(k);
    try {
      URL.revokeObjectURL(entry.url);
    } catch {
      // 忽略已吊销链接
    }
  }
}

function dropCachedKey(key: string): void {
  const existing = blobCache.get(key);
  if (existing) {
    blobCache.delete(key);
    if (existing.refs <= 0) {
      try {
        URL.revokeObjectURL(existing.url);
      } catch {
        // 忽略已吊销链接
      }
    }
  }
  inflight.delete(key);
  notifyKey(key);
}

/** 清除某个图片编号的缩略图与原图 blob 缓存（410/404 回退重传同 sha256 编号前必调） */
export function invalidateImBlob(id: string): void {
  if (!id) return;
  dropCachedKey(cacheKeyOf(id, 'thumb'));
  dropCachedKey(cacheKeyOf(id, 'full'));
}

export function fetchImBlob(
  id: string,
  variant: ImMediaVariant = 'thumb',
): Promise<{ ok: true; url: string; fallbackThumb?: boolean } | { ok: false; expired: boolean; status?: number; retryMs?: number }> {
  const key = cacheKeyOf(id, variant);
  const hit = blobCache.get(key);
  if (hit) {
    // LRU 提至队尾
    blobCache.delete(key);
    blobCache.set(key, hit);
    return Promise.resolve({ ok: true, url: hit.url, fallbackThumb: hit.fallbackThumb });
  }
  const running = inflight.get(key);
  if (running) return running.promise;

  const promise = axiosForBackend({
    url: `/api/images/${encodeURIComponent(id)}`,
    method: 'GET',
    params: variant === 'full' ? { v: variant, wait: FULL_WAIT_S } : { v: variant },
    responseType: 'blob',
  })
    .then((res: { data: unknown; headers?: Record<string, unknown> }) => {
      const hdrVariant = String(res.headers?.['x-image-variant'] ?? res.headers?.['X-Image-Variant'] ?? '').toLowerCase();
      const fallbackThumb = variant === 'full' && hdrVariant === 'thumb';
      const url = URL.createObjectURL(res.data as Blob);
      if (!fallbackThumb) {
        const prev = blobCache.get(key);
        blobCache.set(key, { url, refs: prev?.refs ?? 0, fallbackThumb: false });
        evictOverflow();
      }
      return { ok: true as const, url, fallbackThumb };
    })
    .catch((err: { response?: { status?: number; headers?: Record<string, unknown> } }) => {
      const status = err?.response?.status;
      const expired = status === 410 || status === 404;
      const retryMs = status === 429 || status === 503 ? retryAfterMs(err?.response?.headers, 2000) : 0;
      return { ok: false as const, expired, status, ...(retryMs > 0 ? { retryMs } : {}) };
    })
    .finally(() => {
      if (inflight.get(key)?.promise === promise) {
        inflight.delete(key);
      }
    });

  inflight.set(key, { promise });
  return promise;
}

/** 供聊天气泡与灯箱读取单个图片编号：命中缓存 0 ms 出图，遇 410/404 立刻回报 expired 供外层回退重拉 */
export function useImImageBlob(
  id: string | undefined,
  variant: ImMediaVariant = 'thumb',
  reloadNonce = 0,
): ImBlobState {
  const [rev, setRev] = useState(0);
  const [state, setState] = useState<ImBlobState>(() => {
    if (!id) return { status: 'idle', url: null };
    const hit = blobCache.get(cacheKeyOf(id, variant));
    if (hit) return { status: 'ok', url: hit.url, fallbackThumb: hit.fallbackThumb };
    return { status: 'loading', url: null };
  });

  useEffect(() => {
    if (!id) return undefined;
    const key = cacheKeyOf(id, variant);
    let subs = listeners.get(key);
    if (!subs) {
      subs = new Set();
      listeners.set(key, subs);
    }
    const onBump = (): void => setRev((n) => n + 1);
    subs.add(onBump);
    return () => {
      const cur = listeners.get(key);
      if (!cur) return;
      cur.delete(onBump);
      if (cur.size === 0) listeners.delete(key);
    };
  }, [id, variant]);

  useEffect(() => {
    if (!id) {
      setState({ status: 'idle', url: null });
      return undefined;
    }
    const key = cacheKeyOf(id, variant);
    let cancelled = false;
    let leasedKey: string | null = null;
    let tempUrl: string | null = null;
    let retryTimer: number | null = null;

    const hit = blobCache.get(key);
    if (hit) {
      hit.refs += 1;
      leasedKey = key;
      setState({ status: 'ok', url: hit.url, fallbackThumb: hit.fallbackThumb });
    } else {
      setState({ status: 'loading', url: null });
      const runFetch = (attempt: number): void => {
        void fetchImBlob(id, variant).then((res) => {
          if (cancelled) {
            if (res.ok && res.fallbackThumb) {
              try {
                URL.revokeObjectURL(res.url);
              } catch {
                // 忽略
              }
            }
            return;
          }
          if (res.ok) {
            if (res.fallbackThumb) {
              if (tempUrl) {
                try {
                  URL.revokeObjectURL(tempUrl);
                } catch {
                  // 忽略
                }
              }
              tempUrl = res.url;
              setState({ status: 'ok', url: res.url, fallbackThumb: true });
              if (attempt < 2) {
                retryTimer = window.setTimeout(() => runFetch(attempt + 1), 2000);
              }
            } else {
              const entry = blobCache.get(key);
              if (entry && !leasedKey) {
                entry.refs += 1;
                leasedKey = key;
              }
              setState({ status: 'ok', url: res.url, fallbackThumb: false });
            }
            return;
          }
          if ('expired' in res && res.expired) {
            setState({ status: 'expired', url: null, httpStatus: res.status });
          } else if (attempt < 2) {
            const retryMs = 'retryMs' in res ? res.retryMs : undefined;
            const waitMs = retryMs ?? (attempt === 0 ? 1500 : 4000);
            retryTimer = window.setTimeout(() => runFetch(attempt + 1), waitMs);
          } else {
            const httpStatus = 'status' in res ? res.status : undefined;
            setState({ status: 'error', url: null, httpStatus });
          }
        });
      };
      runFetch(0);
    }

    return () => {
      cancelled = true;
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      if (leasedKey) {
        const entry = blobCache.get(leasedKey);
        if (entry) {
          entry.refs = Math.max(0, entry.refs - 1);
          evictOverflow();
        }
      }
      if (tempUrl) {
        try {
          URL.revokeObjectURL(tempUrl);
        } catch {
          // 忽略
        }
      }
    };
  }, [id, variant, rev, reloadNonce]);

  return state;
}
