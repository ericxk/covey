import { memory } from './workbench.guard';

/** 热门缩略图进程内 LRU 缓存总预算（32 MiB）与单图上限（256 KiB） */
export const THUMB_CACHE_MAX_BYTES = 32 * 1024 * 1024;
export const THUMB_CACHE_ENTRY_MAX_BYTES = 256 * 1024;

export interface StoredImage {
  mime: string;
  data: Buffer;
  /** 实际返回的规格：当请求 full 但服务端仅有 thumb 时为 'thumb' */
  variant: 'thumb' | 'full';
}

interface ThumbCacheEntry {
  mime: string;
  data: Buffer;
  expiresAtMs: number;
}

/** 进程内热门缩略图 LRU 缓存（上限 32 MiB）：内存吃紧时自动清空停写，消除重复 Postgres base64 编解码 */
export class ThumbLruCache {
  private readonly entries = new Map<string, ThumbCacheEntry>();
  private readonly maxBytes: number;
  private totalBytes = 0;

  constructor(maxBytes: number = THUMB_CACHE_MAX_BYTES) {
    this.maxBytes = maxBytes;
  }

  get(id: string, nowMs: number = Date.now()): StoredImage | null {
    if (memory.pressure() !== 'ok') {
      this.clear();
      return null;
    }
    const hit = this.entries.get(id);
    if (!hit) return null;
    if (hit.expiresAtMs <= nowMs) {
      this.delete(id);
      return null;
    }
    this.entries.delete(id);
    this.entries.set(id, hit);
    return { mime: hit.mime, data: hit.data, variant: 'thumb' };
  }

  set(id: string, mime: string, data: Buffer, expiresAtMs: number, nowMs: number = Date.now()): void {
    if (memory.pressure() !== 'ok') {
      this.clear();
      return;
    }
    this.delete(id);
    if (!data.length || data.length > THUMB_CACHE_ENTRY_MAX_BYTES || data.length > this.maxBytes || expiresAtMs <= nowMs) {
      return;
    }
    while (this.totalBytes + data.length > this.maxBytes && this.entries.size > 0) {
      const oldest = this.entries.keys().next().value;
      if (oldest === undefined) break;
      this.delete(oldest);
    }
    this.entries.set(id, { mime, data, expiresAtMs });
    this.totalBytes += data.length;
  }

  delete(id: string): void {
    const prev = this.entries.get(id);
    if (!prev) return;
    this.entries.delete(id);
    this.totalBytes = Math.max(0, this.totalBytes - prev.data.length);
  }

  clear(): void {
    this.entries.clear();
    this.totalBytes = 0;
  }

  stats(): { count: number; bytes: number; maxBytes: number } {
    return { count: this.entries.size, bytes: this.totalBytes, maxBytes: this.maxBytes };
  }
}
