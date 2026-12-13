/**
 * 话题索引（v103，topic_catalog 表，Covey 推的 catalog 条目）的读：按最后活动时间分页列出全部话题（可按专项筛），
 * 和搜索里“网页上没有对话的老话题”那一组（workbench.search.ts）。门面类 workbench.query.service.ts 转过来。
 *
 * 表还没建（妙搭要跑 migrations/20261213-topic-catalog.sql；自托管启动时自己建）：列表回 ready=false，搜索回 null
 * 让调用方退回读历史话题目录（旧 Covey 推的 settings 条目 topic_archive）；表在但还一行都没有（Covey 还没推过）搜索也回 null。
 * 发现表没建以后 RETRY_MS 内不再查，过了再看一次，迁移跑完不用重启服务。
 */
import { Logger } from '@nestjs/common';
import { sql, type SQL } from 'drizzle-orm';
import type { SearchArchiveHit, TopicCatalogPage, TopicCatalogRow } from '@shared/api.interface';
import type { SearchTerm } from '@shared/search';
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
}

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

  /** 一页：最后活动新的在前，同一时刻按 key 倒序（游标唯一）；多取一行看有没有下一页 */
  async page(opts: CatalogPageOptions): Promise<TopicCatalogPage> {
    const empty: TopicCatalogPage = { rows: [], next: null, total: null, ready: false };
    if (this.skipped()) return empty;
    const whereOf = (parts: SQL[]): SQL => (parts.length ? sql`where ${sql.join(parts, sql` and `)}` : sql``);
    const mine: SQL[] = opts.project ? [sql`project_key = ${opts.project}`] : [];
    const after: SQL[] = opts.before ? [sql`(at, key) < (${opts.before.at}::float8, ${opts.before.key})`] : [];
    try {
      const rows: CatalogDbRow[] = asRows<CatalogDbRow>(await this.db.execute(sql`select key, number, title, project_key, essence, at, chat
        from topic_catalog ${whereOf([...mine, ...after])} order by at desc, key desc limit ${opts.limit + 1}`));
      const total: number | null = opts.before
        ? null
        : num(asRows<{ n: number }>(await this.db.execute(sql`select count(*)::int as n from topic_catalog ${whereOf(mine)}`))[0]?.n);
      const more: boolean = rows.length > opts.limit;
      const page: TopicCatalogRow[] = rows.slice(0, opts.limit).map(rowOf);
      const last: TopicCatalogRow | undefined = page[page.length - 1];
      if (page.length) this.filled = true;
      return { rows: page, next: more && last ? `${last.at}_${last.key}` : null, total, ready: true };
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.markMissing();
      return empty;
    }
  }

  /**
   * 搜索里网页上没有对话的老话题（不在 topics 表的索引行）：每个词都中号、标题、专项名或要点（同 shared/search.ts termsHitTopic），
   * 号对上的在前，其余最后活动新的在前，最多 most 条。表没建或还没有行是 null：调用方退回读历史话题目录
   */
  async search(terms: SearchTerm[], most: number): Promise<SearchArchiveHit[] | null> {
    if (this.skipped()) return null;
    const hay: SQL = sql`lower(c.title || ' ' || coalesce(p.title, '') || ' ' || c.essence)`;
    const each: SQL[] = terms.map((t: SearchTerm) => {
      if (t.code) return sql`c.number = ${t.number}`;
      const text: SQL = sql`position(${t.text} in ${hay}) > 0`;
      return t.number !== null ? sql`(c.number = ${t.number} or ${text})` : text;
    });
    const numbers: number[] = terms.flatMap((t: SearchTerm) => (t.number !== null ? [t.number] : []));
    // 号对上的排前面；没有像号的词就不加这一项（Postgres 不认 order by 一个常量）
    const exact: SQL = numbers.length ? sql`(c.number in (${sql.join(numbers.map((n: number) => sql`${n}`), sql`, `)})) desc, ` : sql``;
    try {
      const rows = asRows<{ key: string; number: number | null; title: string; project: string | null; essence: string; at: number }>(
        await this.db.execute(sql`select c.key, c.number, c.title, p.title as project, c.essence, c.at
          from topic_catalog c left join projects p on p.key = c.project_key
          where ${sql.join(each, sql` and `)} and not exists (select 1 from topics t where t.key = c.key)
          order by ${exact}c.at desc, c.key desc limit ${most}`),
      );
      if (!rows.length && !this.filled) {
        this.filled = asRows<{ any: boolean }>(await this.db.execute(sql`select exists (select 1 from topic_catalog) as any`))[0]?.any === true;
        if (!this.filled) return null;
      }
      this.filled = true;
      return rows.map((r) => ({
        key: str(r.key), number: r.number === null || r.number === undefined ? null : num(r.number), title: str(r.title),
        project: str(r.project), essence: str(r.essence), at: num(r.at),
      }));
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
