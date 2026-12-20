/**
 * 话题索引（v103，topic_catalog 表，Covey 推的 catalog 条目）的读：按最后活动时间分页列出全部话题（可按专项筛、可只列更早的），
 * 按号直查，和搜索里“网页上没有对话的老话题”那一组（workbench.search.ts）。门面类 workbench.query.service.ts 转过来。
 *
 * “更早”的话题是索引里不在 topics 表的行（近期话题都在 topics 表、跟快照走）。页面翻更早段时带 older：第一页就是更早的，
 * 不用先翻过前面近两千个近期话题，第一页的 total 就是准确的更早数。
 *
 * 表还没建（妙搭要跑 migrations/20261213-topic-catalog.sql；自托管启动时自己建）：列表回 ready=false，搜索回 null
 * 让调用方退回读历史话题目录（旧 Covey 推的 settings 条目 topic_archive）；表在但还一行都没有（Covey 还没推过）搜索也回 null。
 * 发现表没建以后 RETRY_MS 内不再查，过了再看一次，迁移跑完不用重启服务。
 */
import { Logger } from '@nestjs/common';
import { sql, type SQL } from 'drizzle-orm';
import type { SearchArchiveHit, TopicCatalogPage, TopicCatalogRow } from '@shared/api.interface';
import {
  allowsOlderCatalog,
  fuzzyRecallNeedles,
  termsHitTopic,
  timeRangeCutoff,
  type NormalizedSearchFilters,
  type SearchTerm,
} from '@shared/search';
import type { Executes } from './workbench.guard';
import { asRows, missingTable, num, str } from './workbench.util';

const RETRY_MS = 10 * 60_000;

/** 分页游标：上一页最后一行的 at 和 key，写成 `<at>_<key>`（at 是秒，可带小数） */
export interface CatalogCursor {
  at: number;
  key: string;
}
export interface CatalogPageOptions {
  limit: number;
  before: CatalogCursor | null;
  project: string | null;
  /** 只列不在 topics 表的（更早的）：total 是更早的行数，catalog_total 是不分近期更早的行数 */
  older: boolean;
  /** 按号直查：只回这个号的行（最多 limit 行），不分页 */
  number: number | null;
}

/** 不在 topics 表的索引行（更早的话题）；topics.key 是主键，逐行查一次索引 */
const OLDER: SQL = sql`not exists (select 1 from topics t where t.key = c.key)`;

const CURSOR_RE = /^(\d{1,12}(?:\.\d{1,9})?)_([^\s_][^\s]{0,127})$/u;

/** 页面带来的游标：不是 `<at>_<key>` 是 null（调用方回 400） */
export function catalogCursor(raw: string): CatalogCursor | null {
  const m: RegExpExecArray | null = CURSOR_RE.exec(raw);
  return m ? { at: Number(m[1]), key: m[2] } : null;
}

interface CatalogDbRow {
  key: string;
  number: number | null;
  title: string;
  project_key: string | null;
  essence: string;
  at: number;
  chat: string;
}

const rowOf = (r: CatalogDbRow): TopicCatalogRow => ({
  key: str(r.key),
  number: r.number === null || r.number === undefined ? null : num(r.number),
  title: str(r.title),
  project_key: r.project_key ? str(r.project_key) : null,
  essence: str(r.essence),
  at: num(r.at),
  chat: str(r.chat),
});

export class CatalogReads {
  private readonly logger = new Logger('CatalogReads');
  private readonly db: Executes;
  /** 发现表没建的时刻（毫秒，0 是没发现过）；日志只记第一次 */
  private missingAt = 0;
  private missingLogged = false;
  /** 表里有过行：Covey 推过索引以后不会再空，不用每次搜索都看一遍 */
  private filled = false;

  constructor(db: Executes) {
    this.db = db;
  }

  /**
   * 一页：最后活动新的在前，同一时刻按 key 倒序（游标唯一）；多取一行看有没有下一页。第一页（不带 before）给 total 和 catalog_total：
   * 带 older 时 total 是更早的行数，不带时两个一样；带 project 都只数这个专项的。带 number 时按号直查，不分页、不给 catalog_total
   */
  async page(opts: CatalogPageOptions): Promise<TopicCatalogPage> {
    const empty: TopicCatalogPage = { rows: [], next: null, total: null, ready: false };
    if (this.skipped()) return empty;
    const whereOf = (parts: SQL[]): SQL => (parts.length ? sql`where ${sql.join(parts, sql` and `)}` : sql``);
    const scope: SQL[] = opts.project ? [sql`c.project_key = ${opts.project}`] : [];
    const mine: SQL[] = opts.older ? [...scope, OLDER] : scope;
    const cols: SQL = sql`c.key, c.number, c.title, c.project_key, c.essence, c.at, c.chat`;
    try {
      if (opts.number !== null) {
        const hits: CatalogDbRow[] = asRows<CatalogDbRow>(await this.db.execute(sql`select ${cols}
          from topic_catalog c ${whereOf([sql`c.number = ${opts.number}`, ...mine])} order by c.at desc, c.key desc limit ${opts.limit}`));
        if (hits.length) this.filled = true;
        return { rows: hits.map(rowOf), next: null, total: hits.length, ready: true };
      }
      const after: SQL[] = opts.before ? [sql`(c.at, c.key) < (${opts.before.at}::float8, ${opts.before.key})`] : [];
      const rows: CatalogDbRow[] = asRows<CatalogDbRow>(await this.db.execute(sql`select ${cols}
        from topic_catalog c ${whereOf([...mine, ...after])} order by c.at desc, c.key desc limit ${opts.limit + 1}`));
      const more: boolean = rows.length > opts.limit;
      const page: TopicCatalogRow[] = rows.slice(0, opts.limit).map(rowOf);
      const last: TopicCatalogRow | undefined = page[page.length - 1];
      if (page.length) this.filled = true;
      const next: string | null = more && last ? `${last.at}_${last.key}` : null;
      if (opts.before) return { rows: page, next, total: null, catalog_total: null, ready: true };
      const olderCount: SQL = opts.older ? sql`, count(*) filter (where ${OLDER})::int as older` : sql``;
      const counts = asRows<{ n: number; older?: number }>(
        await this.db.execute(sql`select count(*)::int as n${olderCount} from topic_catalog c ${whereOf(scope)}`),
      )[0];
      const all: number = num(counts?.n);
      return { rows: page, next, total: opts.older ? num(counts?.older) : all, catalog_total: all, ready: true };
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.markMissing();
      return empty;
    }
  }

  /**
   * 搜索里网页上没有对话的老话题（不在 topics 表的索引行）：先走精确 SQL 召回，命中不足时用鸽巢半段做一次有上限的容错候选召回
   * 并由 shared/search.ts termsHitTopic 精确校验，同时支持 scope / layer / status / time 结构化筛选。
   * 表没建或还没有行是 null：调用方退回读历史话题目录
   */
  async search(terms: SearchTerm[], most: number, filters?: NormalizedSearchFilters): Promise<SearchArchiveHit[] | null> {
    if (this.skipped()) return null;
    if (filters && !allowsOlderCatalog(filters)) return [];
    const hay: SQL = sql`lower(c.title || ' ' || coalesce(p.title, '') || ' ' || c.essence)`;
    const each: SQL[] = terms.map((t: SearchTerm) => {
      if (t.code) return sql`c.number = ${t.number}`;
      const text: SQL = sql`position(${t.text} in ${hay}) > 0`;
      return t.number !== null ? sql`(c.number = ${t.number} or ${text})` : text;
    });
    const extraWhere: SQL[] = [OLDER];
    if (filters) {
      if (filters.scope === 'butler') {
        extraWhere.push(sql`c.chat = '' and (c.project_key is null or c.project_key = '')`);
      } else if (filters.scope && filters.scope !== 'all') {
        extraWhere.push(sql`c.project_key = ${filters.scope}`);
      }
      if (filters.layer === 'topic') extraWhere.push(sql`(c.project_key is null or c.project_key = '' or coalesce(p.data->>'mode', 'project') = 'group')`);
      else if (filters.layer === 'project_topic') extraWhere.push(sql`c.project_key is not null and c.project_key <> '' and coalesce(p.data->>'mode', 'project') <> 'group'`);
      const cutoff: number = timeRangeCutoff(filters.time, Math.floor(Date.now() / 1000), filters.after);
      if (cutoff > 0) extraWhere.push(sql`c.at >= ${cutoff}`);
    }
    const numbers: number[] = terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : []));
    // 号对上的排前面；没有像号的词就不加这一项（Postgres 不认 order by 一个常量）。没号的行这一项是 null，desc 会把 null 排最前，
    // 当成“没对上”：不然标题里带“12”的没号老话题会排到 T12 前面
    const exact: SQL = numbers.length
      ? sql`coalesce(c.number in (${sql.join(numbers.map((n: number) => sql`${n}`), sql`, `)}), false) desc, `
      : sql``;
    const mapRow = (r: {
      key: string; number: number | null; title: string; project: string | null; essence: string; at: number; chat: string; project_key: string | null;
    }): SearchArchiveHit => ({
      key: str(r.key), number: r.number === null || r.number === undefined ? null : num(r.number), title: str(r.title),
      project: str(r.project), essence: str(r.essence), at: num(r.at),
      chat: str(r.chat), project_key: r.project_key ? str(r.project_key) : null,
    });
    try {
      const rows = asRows<{
        key: string; number: number | null; title: string; project: string | null; essence: string; at: number; chat: string; project_key: string | null;
      }>(
        await this.db.execute(sql`select c.key, c.number, c.title, p.title as project, c.essence, c.at, c.chat, c.project_key
          from topic_catalog c left join projects p on p.key = c.project_key
          where ${sql.join([...each, ...extraWhere], sql` and `)}
          order by ${exact}c.at desc, c.key desc limit ${most}`),
      );
      if (!rows.length && !this.filled) {
        this.filled = asRows<{ any: boolean }>(await this.db.execute(sql`select exists (select 1 from topic_catalog) as any`))[0]?.any === true;
        if (!this.filled) return null;
      }
      this.filled = true;
      const out: SearchArchiveHit[] = rows.map(mapRow);
      if (out.length < most) {
        const pieces: string[] = fuzzyRecallNeedles(terms);
        if (pieces.length) {
          const seen = new Set<string>(out.map((r: SearchArchiveHit) => r.key));
          const recallOr: SQL = sql`(${sql.join(pieces.map((pc: string) => sql`position(${pc} in ${hay}) > 0`), sql` or `)})`;
          const codeWhere: SQL[] = terms
            .filter((t: SearchTerm) => t.code && t.number !== null)
            .map((t: SearchTerm) => sql`c.number = ${t.number}`);
          const excludeExact: SQL[] = seen.size
            ? [sql`c.key not in (${sql.join([...seen].map((k: string) => sql`${k}`), sql`, `)})`]
            : [];
          const cands = asRows<{
            key: string; number: number | null; title: string; project: string | null; essence: string; at: number; chat: string; project_key: string | null;
          }>(
            await this.db.execute(sql`select c.key, c.number, c.title, p.title as project, c.essence, c.at, c.chat, c.project_key
              from topic_catalog c left join projects p on p.key = c.project_key
              where ${sql.join([recallOr, ...codeWhere, ...excludeExact, ...extraWhere], sql` and `)}
              order by ${exact}c.at desc, c.key desc limit 200`),
          );
          for (const raw of cands) {
            const mapped: SearchArchiveHit = mapRow(raw);
            if (seen.has(mapped.key)) continue;
            const text: string = `${mapped.title} ${mapped.project} ${mapped.essence}`.toLowerCase();
            if (!termsHitTopic(terms, mapped.number, text)) continue;
            seen.add(mapped.key);
            out.push(mapped);
            if (out.length >= most) break;
          }
        }
      }
      return out;
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.markMissing();
      return null;
    }
  }

  /** v115：按 T 号查单条全量索引行（命中 idx_topic_catalog_number）；表未建时优雅返回 null */
  async findByNumber(number: number): Promise<TopicCatalogRow | null> {
    if (this.skipped() || !Number.isInteger(number) || number < 1) return null;
    try {
      const hits: CatalogDbRow[] = asRows<CatalogDbRow>(await this.db.execute(sql`select c.key, c.number, c.title, c.project_key, c.essence, c.at, c.chat
        from topic_catalog c where c.number = ${number} order by c.at desc, c.key desc limit 1`));
      if (hits.length) {
        this.filled = true;
        return rowOf(hits[0]);
      }
      return null;
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.markMissing();
      return null;
    }
  }

  private skipped(): boolean {
    return this.missingAt > 0 && Date.now() - this.missingAt < RETRY_MS;
  }

  private markMissing(): void {
    this.missingAt = Date.now();
    if (this.missingLogged) return;
    this.missingLogged = true;
    this.logger.warn('topic_catalog 表还没建：全部话题列表先回空、搜索退回读历史话题目录，隔 10 分钟再看（妙搭跑 migrations/20261213-topic-catalog.sql）');
  }
}
