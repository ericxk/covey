import { Injectable, Inject, BadRequestException, ServiceUnavailableException } from '@nestjs/common';
import type { Executes } from './workbench.guard';
import { sql } from 'drizzle-orm';
import type {
  ImageBatchUploadRequest,
  ImageBatchUploadResponse,
  ImageHaveRequest,
  ImageHaveResponse,
  ImageUploadRequest,
} from '@shared/api.interface';
import { arr, asRows, num, str } from './workbench.util';
import { BlobPlace, imagePath, missingColumn } from './workbench.blobs';
import { memory } from './workbench.guard';
import { imageBytes } from './workbench.limits';
import { IMAGE_BLOBS, WB_DB } from './workbench.tokens';
import { THUMB_CACHE_MAX_BYTES, ThumbLruCache, type StoredImage } from './workbench.thumb-cache';
import { canHold, waitFor, wake } from './workbench.wake';

export { THUMB_CACHE_MAX_BYTES, ThumbLruCache, type StoredImage } from './workbench.thumb-cache';

/** 一轮的图片（Covey 数据约定 v19，T582）：Covey 经 /openapi 传上来，页面只经 /api/images/:id 取（要登录、只有用户）。
 *  不发签名直链给页面、不放公开存储；过期（消息之后 90 天）的每小时清一次。
 *  v44（T876）：字节放妙搭文件存储，images 表只存路径（thumb_path、full_path）和元数据；文件存储用不了、库还没有路径列时照旧放 bytea。
 *  老的 bytea 行照常读；有路径也有 bytea 的（回迁复制过、还没清）先读文件存储，取不到再读 bytea。 */
const ID = /^[0-9a-f]{16,64}$/u;
const MIMES: readonly string[] = ['image/webp', 'image/png', 'image/jpeg', 'image/gif'];
/** 一份图片的字节上限：请求体上限推出来（workbench.limits.ts），1 MiB 的旧上限下是 760 KB */
export const MAX_IMAGE_BYTES = imageBytes();
/** 批量上传缩略图上限：单次最多 20 张、总解码字节不超过 1 MiB */
export const BATCH_IMAGE_MAX = 20;
export const BATCH_IMAGE_TOTAL_BYTES = 1024 * 1024;
const IMAGE_FULL_STEP_MS = 200;
const HAVE_MAX = 200;
const SWEEP_MS = 3600 * 1000;
/** 回迁一次最多搬几行（每行两份） */
export const BACKFILL_MAX = 50;

interface ImageRow {
  mime: string;
  path: string | null;
  data: string | null;
  expired: boolean | null;
  has_full?: boolean | null;
  exp_sec?: number | null;
}

interface ValidBatchThumb {
  id: string;
  mime: string;
  w: number;
  h: number;
  data: Buffer;
  b64: string;
  at: string;
  expiresAtMs: number;
}

/** 取一份的结果：字节；'expired' 过了消息之后 90 天（控制器回 410）；null 网页上没有这张图（404）。
 *  文件存储这会儿取不到时 get 抛 ServiceUnavailableException（503），页面过一会儿再取，不说成过期或没有 */
export type ImageGot = StoredImage | 'expired' | null;

@Injectable()
export class WorkbenchImagesService {
  private swept = 0;
  private readonly thumbCache = new ThumbLruCache(THUMB_CACHE_MAX_BYTES);

  constructor(
    @Inject(WB_DB) private readonly db: Executes,
    @Inject(IMAGE_BLOBS) private readonly blobs: BlobPlace,
  ) {}

  thumbCacheStats(): { count: number; bytes: number; maxBytes: number } {
    return this.thumbCache.stats();
  }

  /** Covey 传一份（thumb 或 full）；同一个 id 再传就覆盖那一份 */
  async upload(body: ImageUploadRequest): Promise<{ ok: true }> {
    const id: string = str(body?.id);
    const v: string = str(body?.v);
    const mime: string = str(body?.mime);
    if (!ID.test(id)) throw new BadRequestException('id 要是 16–64 位十六进制');
    if (v !== 'thumb' && v !== 'full') throw new BadRequestException('v 只能是 thumb 或 full');
    if (!MIMES.includes(mime)) throw new BadRequestException('只收 webp、png、jpeg、gif');
    if (memory.pressure() !== 'ok') throw new ServiceUnavailableException('服务端内存紧张，稍后再传');
    const data: Buffer = Buffer.from(str(body?.data), 'base64');
    if (!data.length) throw new BadRequestException('data 为空');
    if (data.length > MAX_IMAGE_BYTES) throw new BadRequestException('图片太大');
    const w: number = Math.max(0, Math.floor(num(body?.w)));
    const h: number = Math.max(0, Math.floor(num(body?.h)));
    const expires: number = num(body?.expires_at);
    if (!expires) throw new BadRequestException('要有 expires_at（秒）');
    const at: string = new Date(expires * 1000).toISOString();
    const path: string | null = await this.store(id, v, mime, data);
    if (path !== null && (await this.writePath(id, v, mime, w, h, path, at))) {
      if (v === 'thumb') this.thumbCache.set(id, mime, data, expires * 1000);
      else wake('image_full');
      await this.sweep();
      return { ok: true };
    }
    // 现网的库连接把 Buffer 参数当文字传（bytea 列报 42804），所以按 base64 文字传、在库里 decode
    const b64: string = data.toString('base64');
    if (v === 'thumb') {
      await this.db.execute(sql`insert into images(id, mime, w, h, thumb_data, expires_at) values (${id}, ${mime}, ${w}, ${h}, decode(${b64}, 'base64'), ${at})
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_data = excluded.thumb_data,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
      this.thumbCache.set(id, mime, data, expires * 1000);
    } else {
      await this.db.execute(sql`insert into images(id, mime, w, h, full_data, expires_at) values (${id}, ${mime}, ${w}, ${h}, decode(${b64}, 'base64'), ${at})
        on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, full_data = excluded.full_data,
          expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
      wake('image_full');
    }
    await this.sweep();
    return { ok: true };
  }

  /** 批量上传缩略图（单次最多 20 张、总解码字节不超过 1 MiB，面向头像等小图消除网关限流） */
  async uploadBatch(body: ImageBatchUploadRequest): Promise<ImageBatchUploadResponse> {
    if (memory.pressure() !== 'ok') throw new ServiceUnavailableException('服务端内存紧张，稍后再传');
    const rawItems: ImageUploadRequest[] = arr<ImageUploadRequest>(body?.items);
    if (rawItems.length > BATCH_IMAGE_MAX) {
      throw new BadRequestException(`一批最多上传 ${BATCH_IMAGE_MAX} 张缩略图`);
    }
    if (!rawItems.length) return { ok: true, uploaded: [] };
    const byId = new Map<string, ValidBatchThumb>();
    const rejected: Array<{ id: string; reason: string }> = [];
    let totalBytes = 0;
    for (const item of rawItems) {
      const id: string = str(item?.id);
      const v: string = str(item?.v);
      const mime: string = str(item?.mime);
      if (!ID.test(id)) {
        rejected.push({ id, reason: 'id 不合法' });
        continue;
      }
      if (v !== 'thumb') {
        rejected.push({ id, reason: '批量上传仅支持 thumb' });
        continue;
      }
      if (!MIMES.includes(mime)) {
        rejected.push({ id, reason: '不支持的图片格式' });
        continue;
      }
      const data: Buffer = Buffer.from(str(item?.data), 'base64');
      if (!data.length) {
        rejected.push({ id, reason: 'data 为空' });
        continue;
      }
      if (data.length > MAX_IMAGE_BYTES) {
        rejected.push({ id, reason: '图片太大' });
        continue;
      }
      const expires: number = num(item?.expires_at);
      if (!expires) {
        rejected.push({ id, reason: '缺少 expires_at' });
        continue;
      }
      totalBytes += data.length;
      if (totalBytes > BATCH_IMAGE_TOTAL_BYTES) {
        throw new BadRequestException('批量缩略图总大小超过 1 MiB 上限');
      }
      byId.set(id, {
        id,
        mime,
        w: Math.max(0, Math.floor(num(item?.w))),
        h: Math.max(0, Math.floor(num(item?.h))),
        data,
        b64: data.toString('base64'),
        at: new Date(expires * 1000).toISOString(),
        expiresAtMs: expires * 1000,
      });
    }
    const valid: ValidBatchThumb[] = Array.from(byId.values());
    if (!valid.length) {
      return { ok: true, uploaded: [], ...(rejected.length ? { rejected } : {}) };
    }
    const uploaded: string[] = [];
    const blobItems: Array<ValidBatchThumb & { path: string }> = [];
    const byteaItems: ValidBatchThumb[] = [];
    for (const it of valid) {
      const path: string | null = await this.store(it.id, 'thumb', it.mime, it.data);
      if (path !== null) blobItems.push({ ...it, path });
      else byteaItems.push(it);
    }
    if (blobItems.length) {
      let bulkOk = false;
      try {
        const rowsJson = JSON.stringify(
          blobItems.map((it) => ({ id: it.id, mime: it.mime, w: it.w, h: it.h, path: it.path, expires_at: it.at })),
        );
        await this.db.execute(sql`insert into images(id, mime, w, h, thumb_path, expires_at)
          select r.id, r.mime, r.w, r.h, r.path, r.expires_at::timestamptz
          from jsonb_to_recordset(${rowsJson}::jsonb) as r(id varchar(64), mime varchar(32), w integer, h integer, path text, expires_at text)
          on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_path = excluded.thumb_path, thumb_data = null,
            expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
        this.blobs.columns = true;
        bulkOk = true;
        for (const it of blobItems) {
          this.thumbCache.set(it.id, it.mime, it.data, it.expiresAtMs);
          uploaded.push(it.id);
        }
      } catch (e) {
        if (missingColumn(e)) {
          this.blobs.noColumns();
          await this.blobs.store?.remove(blobItems.map((it) => it.path)).catch(() => undefined);
          byteaItems.push(...blobItems);
          bulkOk = true;
        }
      }
      if (!bulkOk) {
        for (const it of blobItems) {
          if (await this.writePath(it.id, 'thumb', it.mime, it.w, it.h, it.path, it.at)) {
            this.thumbCache.set(it.id, it.mime, it.data, it.expiresAtMs);
            uploaded.push(it.id);
          } else {
            byteaItems.push(it);
          }
        }
      }
    }
    if (byteaItems.length) {
      let bulkByteaOk = false;
      try {
        const rowsJson = JSON.stringify(
          byteaItems.map((it) => ({ id: it.id, mime: it.mime, w: it.w, h: it.h, b64: it.b64, expires_at: it.at })),
        );
        await this.db.execute(sql`insert into images(id, mime, w, h, thumb_data, expires_at)
          select r.id, r.mime, r.w, r.h, decode(r.b64, 'base64'), r.expires_at::timestamptz
          from jsonb_to_recordset(${rowsJson}::jsonb) as r(id varchar(64), mime varchar(32), w integer, h integer, b64 text, expires_at text)
          on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_data = excluded.thumb_data,
            expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
        bulkByteaOk = true;
      } catch {
        bulkByteaOk = false;
      }
      if (!bulkByteaOk) {
        for (const it of byteaItems) {
          await this.db.execute(sql`insert into images(id, mime, w, h, thumb_data, expires_at) values (${it.id}, ${it.mime}, ${it.w}, ${it.h}, decode(${it.b64}, 'base64'), ${it.at})
            on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_data = excluded.thumb_data,
              expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
        }
      }
      for (const it of byteaItems) {
        this.thumbCache.set(it.id, it.mime, it.data, it.expiresAtMs);
        uploaded.push(it.id);
      }
    }
    await this.sweep();
    return { ok: true, uploaded, ...(rejected.length ? { rejected } : {}) };
  }

  /** 存进文件存储，回路径；不该或不能存（自托管、库没有路径列、平台报错）是 null，调用方存 bytea */
  private async store(id: string, v: 'thumb' | 'full', mime: string, data: Buffer): Promise<string | null> {
    if (!this.blobs.usable() || !this.blobs.store) return null;
    try {
      const path: string = await this.blobs.store.put(imagePath(id, v, mime), data, mime);
      this.blobs.ok();
      return path;
    } catch (e) {
      this.blobs.failed('存图', e);
      return null;
    }
  }

  /** 路径写进库；这一份原来的 bytea 清掉（同一份的新字节在文件存储里）。库还没有路径列回 false */
  private async writePath(id: string, v: 'thumb' | 'full', mime: string, w: number, h: number, path: string, at: string): Promise<boolean> {
    try {
      if (v === 'thumb') {
        await this.db.execute(sql`insert into images(id, mime, w, h, thumb_path, expires_at) values (${id}, ${mime}, ${w}, ${h}, ${path}, ${at})
          on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, thumb_path = excluded.thumb_path, thumb_data = null,
            expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
      } else {
        await this.db.execute(sql`insert into images(id, mime, w, h, full_path, expires_at) values (${id}, ${mime}, ${w}, ${h}, ${path}, ${at})
          on conflict (id) do update set mime = excluded.mime, w = excluded.w, h = excluded.h, full_path = excluded.full_path, full_data = null,
            expires_at = greatest(images.expires_at, excluded.expires_at), _updated_at = now()`);
      }
      this.blobs.columns = true;
      return true;
    } catch (e) {
      if (!missingColumn(e)) throw e;
      this.blobs.noColumns();
      // 刚存进文件存储的那份没人引用了，删掉（删不掉也不影响这次退回 bytea）
      await this.blobs.store?.remove([path]).catch(() => undefined);
      return false;
    }
  }

  /** 哪些 id 已有（默认两份都有；v='thumb' 时仅检查缩略图，供头像极速通道使用） */
  async have(body: ImageHaveRequest): Promise<ImageHaveResponse> {
    const ids: string[] = arr<unknown>(body?.ids).map((x: unknown) => str(x)).filter((x: string) => ID.test(x)).slice(0, HAVE_MAX);
    if (!ids.length) return { have: [] };
    const thumbOnly = body?.v === 'thumb';
    const list = sql.join(ids.map((x: string) => sql`${x}`), sql`, `);
    const res = await this.withColumns(
      () => this.db.execute(
        thumbOnly
          ? sql`select id from images where id in (${list})
              and (thumb_data is not null or thumb_path is not null) and expires_at > now()`
          : sql`select id from images where id in (${list})
              and (thumb_data is not null or thumb_path is not null) and (full_data is not null or full_path is not null) and expires_at > now()`,
      ),
      () => this.db.execute(
        thumbOnly
          ? sql`select id from images where id in (${list})
              and thumb_data is not null and expires_at > now()`
          : sql`select id from images where id in (${list})
              and thumb_data is not null and full_data is not null and expires_at > now()`,
      ),
    );
    return { have: asRows<{ id: string }>(res).map((r: { id: string }) => r.id) };
  }

  /** 页面取一份：过期了是 'expired'（还没清掉的行；清掉了就和没有一样是 null，过没过期由 Covey 推的 gone 说），没有是 null；
   *  有这一行、字节在文件存储里却取不到（连不上、超时）抛 503。以前这三种都回 404，页面全画成“已过期，网页上只留 90 天”
   *  （2026-11-30 现网：文件存储 ETIMEDOUT，刚发的图显示已过期） */
  async get(id: string, v: 'thumb' | 'full'): Promise<ImageGot> {
    if (!ID.test(id)) return null;
    if (v === 'thumb') {
      const cached = this.thumbCache.get(id);
      if (cached) return cached;
    }
    const res = await this.withColumns(
      () => this.db.execute(
        v === 'thumb'
          ? sql`select mime, thumb_path as path, case when thumb_path is null then encode(thumb_data, 'base64') end as data,
              expires_at <= now() as expired, extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`
          : sql`select mime, coalesce(full_path, case when full_data is null then thumb_path end) as path,
              case when full_path is null then encode(coalesce(full_data, case when thumb_path is null then thumb_data end), 'base64') end as data,
              expires_at <= now() as expired, (full_path is not null or full_data is not null) as has_full,
              extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`,
      ),
      () => this.db.execute(
        v === 'thumb'
          ? sql`select mime, null as path, encode(thumb_data, 'base64') as data, expires_at <= now() as expired,
              extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`
          : sql`select mime, null as path, encode(coalesce(full_data, thumb_data), 'base64') as data, expires_at <= now() as expired,
              (full_data is not null) as has_full, extract(epoch from expires_at)::double precision as exp_sec from images where id = ${id}`,
      ),
    );
    const row: ImageRow | undefined = asRows<ImageRow>(res)[0];
    if (!row) return null;
    if (row.expired === true) {
      this.thumbCache.delete(id);
      return 'expired';
    }
    const mime: string = MIMES.includes(row.mime) ? row.mime : 'application/octet-stream';
    const variant: 'thumb' | 'full' = v === 'thumb' ? 'thumb' : row.has_full === true ? 'full' : 'thumb';
    const expMs: number = num(row.exp_sec) > 0 ? num(row.exp_sec) * 1000 : Date.now() + 600_000;
    if (row.path) {
      const got: Buffer | null | 'unavailable' = await this.fetchBlob(row.path);
      if (got && got !== 'unavailable') {
        if (v === 'thumb') this.thumbCache.set(id, mime, got, expMs);
        return { mime, data: got, variant };
      }
      // 文件存储里没有或取不到：回迁复制过的行 bytea 还在，再读一次 bytea
      const old = asRows<{ data: string | null }>(await this.db.execute(
        v === 'thumb'
          ? sql`select encode(thumb_data, 'base64') as data from images where id = ${id}`
          : sql`select encode(coalesce(full_data, thumb_data), 'base64') as data from images where id = ${id}`,
      ))[0];
      if (old?.data) {
        const buf = decode64(old.data);
        if (v === 'thumb') this.thumbCache.set(id, mime, buf, expMs);
        return { mime, data: buf, variant };
      }
      if (got === 'unavailable') throw new ServiceUnavailableException('图片暂时取不到，稍后再试');
      return null;
    }
    if (!row.data) return null;
    const buf = decode64(row.data);
    if (v === 'thumb') this.thumbCache.set(id, mime, buf, expMs);
    return { mime, data: buf, variant };
  }

  /** 按需等待原图补传（仅在 v='full'、waitMs>0 且当前只有 thumb 时挂等，补传完成毫秒唤醒，超时回退 thumb） */
  async getWait(
    id: string,
    v: 'thumb' | 'full',
    waitMs = 0,
    aborted: () => boolean = () => false,
  ): Promise<ImageGot> {
    let latest: ImageGot = await this.get(id, v);
    if (v !== 'full' || waitMs <= 0 || !latest || latest === 'expired' || latest.variant === 'full' || !canHold('image_full')) {
      return latest;
    }
    let firstCheck = true;
    return waitFor<ImageGot>(
      'image_full',
      waitMs,
      IMAGE_FULL_STEP_MS,
      async () => {
        if (firstCheck) {
          firstCheck = false;
          return null;
        }
        latest = await this.get(id, 'full');
        if (!latest || latest === 'expired' || latest.variant === 'full') return latest;
        return null;
      },
      () => latest,
      aborted,
    );
  }

  /** 文件存储里的一份；没有这个文件是 null，这会儿取不到（连不上、超时、平台报错）是 'unavailable' */
  private async fetchBlob(path: string): Promise<Buffer | null | 'unavailable'> {
    if (!this.blobs.store) return 'unavailable';
    try {
      return await this.blobs.store.get(path);
    } catch (e) {
      this.blobs.failed('取图', e);
      return 'unavailable';
    }
  }

  /**
   * 历史回迁（T876，只经开放接口手动触发，不自动跑）：把还只在 bytea 里的图搬进文件存储，一次最多 limit 行。
   * drop=false（默认）只复制：写上路径、bytea 留着，页面先读文件存储、取不到再读 bytea，不会丢；drop=true 才在复制并读回核对大小以后清掉 bytea。
   * 回 搬了几份、清了几份、还剩几行、出错几份。
   */
  async backfill(limit: number, drop: boolean): Promise<{ copied: number; dropped: number; left: number; errors: number; store: 'file' | 'db' }> {
    const out = { copied: 0, dropped: 0, left: 0, errors: 0, store: this.blobs.mode };
    if (!this.blobs.store || !this.blobs.usable()) return out;
    const n: number = Math.min(BACKFILL_MAX, Math.max(1, Math.floor(limit) || 1));
    const rows = asRows<{ id: string; mime: string; thumb: string | null; full: string | null; tp: string | null; fp: string | null }>(
      await this.withColumns(
        () => this.db.execute(sql`select id, mime, encode(thumb_data, 'base64') as thumb, encode(full_data, 'base64') as full,
          thumb_path as tp, full_path as fp from images where expires_at > now()
          and ((thumb_data is not null and (thumb_path is null or ${drop})) or (full_data is not null and (full_path is null or ${drop})))
          order by _created_at asc limit ${n}`),
        () => Promise.resolve([]),
      ),
    );
    for (const r of rows) {
      for (const v of ['thumb', 'full'] as const) {
        const b64: string | null = v === 'thumb' ? r.thumb : r.full;
        if (!b64) continue;
        const data: Buffer = decode64(b64);
        try {
          let path: string | null = v === 'thumb' ? r.tp : r.fp;
          if (!path) {
            path = await this.blobs.store.put(imagePath(r.id, v, r.mime), data, r.mime);
            await this.db.execute(v === 'thumb'
              ? sql`update images set thumb_path = ${path}, _updated_at = now() where id = ${r.id} and thumb_path is null`
              : sql`update images set full_path = ${path}, _updated_at = now() where id = ${r.id} and full_path is null`);
            out.copied += 1;
          }
          if (drop) {
            const back: Buffer | null = await this.blobs.store.get(path);
            if (!back || back.length !== data.length) throw new Error('读回的大小对不上');
            await this.db.execute(v === 'thumb'
              ? sql`update images set thumb_data = null, _updated_at = now() where id = ${r.id} and thumb_path = ${path}`
              : sql`update images set full_data = null, _updated_at = now() where id = ${r.id} and full_path = ${path}`);
            out.dropped += 1;
          }
        } catch (e) {
          out.errors += 1;
          this.blobs.failed('回迁', e);
        }
      }
    }
    const left = asRows<{ n: number }>(await this.withColumns(
      () => this.db.execute(sql`select count(*)::int as n from images where expires_at > now()
        and ((thumb_data is not null and thumb_path is null) or (full_data is not null and full_path is null))`),
      () => this.db.execute(sql`select count(*)::int as n from images where expires_at > now()`),
    ))[0];
    out.left = num(left?.n);
    return out;
  }

  /** 先按有路径列的写法查；库还没迁（列不存在）就记下、改用老写法 */
  private async withColumns<T>(withCols: () => Promise<T>, without: () => Promise<T>): Promise<T> {
    if (this.blobs.columns === false) return without();
    try {
      const r: T = await withCols();
      this.blobs.columns = true;
      return r;
    } catch (e) {
      if (!missingColumn(e)) throw e;
      this.blobs.noColumns();
      return without();
    }
  }

  /** 过期的删掉：每小时最多一次，跟着上传做。文件存储里的先删（删不掉的下次再删），再删行 */
  private async sweep(): Promise<void> {
    const now: number = Date.now();
    if (now - this.swept < SWEEP_MS) return;
    this.swept = now;
    if (this.blobs.store && this.blobs.columns !== false) {
      const gone = asRows<{ id: string; tp: string | null; fp: string | null }>(await this.withColumns(
        () => this.db.execute(sql`select id, thumb_path as tp, full_path as fp from images where expires_at < now() and (thumb_path is not null or full_path is not null) limit 500`),
        () => Promise.resolve([]),
      ));
      const paths: string[] = gone.flatMap((r) => [r.tp, r.fp]).filter((p): p is string => !!p);
      let removed: string[] = [];
      if (paths.length) {
        try {
          await this.blobs.store.remove(paths);
          removed = gone.map((r) => r.id);
        } catch (e) {
          this.blobs.failed('清过期图', e);
        }
      }
      // 只删没有文件的行和文件已删掉的行；文件没删掉的（或这一轮没轮到的）留到下一轮，不留下没人引用的文件
      const ids = removed.length ? sql` or id in (${sql.join(removed.map((x: string) => sql`${x}`), sql`, `)})` : sql``;
      await this.db.execute(sql`delete from images where expires_at < now() and ((thumb_path is null and full_path is null)${ids})`);
      return;
    }
    await this.db.execute(sql`delete from images where expires_at < now()`);
  }
}

/** encode() 每 76 个字符换一行 */
function decode64(b64: string): Buffer {
  return Buffer.from(b64.replace(/\s+/gu, ''), 'base64');
}
