import { randomBytes } from 'node:crypto';
import { BadRequestException, Inject, Injectable } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  normalizeShareInput,
  type CreateShareResponse,
  type ShareDocumentInput,
  type ShareMeta,
  type ShareTurn,
} from '@shared/shareHtml';
import type { Executes } from './workbench.guard';
import { WB_DB } from './workbench.tokens';
import { asRows, obj, safeJson, str } from './workbench.util';

const SHARE_PREFIX = 'share:';
const TOKEN_RE = /^[0-9a-f]{32}$/u;
const MAX_SHARES_KEPT = 50;

export interface StoredShare extends ShareDocumentInput {
  token: string;
  createdAt: number;
  expiresAt: number | null;
}

/** 网页只读分享快照服务：存在现有 sync_state 表（name='share:<32hex>'），妙搭与自托管零迁移共用 */
@Injectable()
export class WorkbenchSharesService {
  constructor(@Inject(WB_DB) private readonly db: Executes) {}

  async create(raw: unknown): Promise<CreateShareResponse> {
    const nowSec = Math.floor(Date.now() / 1000);
    const parsed = normalizeShareInput(raw, nowSec);
    if ('error' in parsed) throw new BadRequestException(parsed.error);
    const clean = parsed.value;
    const token = randomBytes(16).toString('hex');
    const stored: StoredShare = {
      token,
      title: clean.title,
      ...(clean.subtitle ? { subtitle: clean.subtitle } : {}),
      turns: clean.turns,
      theme: clean.theme,
      createdAt: nowSec,
      expiresAt: clean.expiresAt,
    };
    const key = SHARE_PREFIX + token;
    await this.db.execute(
      sql`insert into sync_state(name, value) values (${key}, ${JSON.stringify(stored)}::jsonb)
          on conflict (name) do update set value = excluded.value, _updated_at = now()`,
    );
    return {
      token,
      url: `/share/${token}`,
      title: stored.title,
      created_at: stored.createdAt,
      expires_at: stored.expiresAt,
    };
  }

  async list(): Promise<ShareMeta[]> {
    const nowSec = Math.floor(Date.now() / 1000);
    const res = await this.db.execute(
      sql`select name, value from sync_state where name like 'share:%' order by _updated_at desc limit ${MAX_SHARES_KEPT}`,
    );
    const rows = asRows<{ name: string; value: unknown }>(res);
    const out: ShareMeta[] = [];
    for (const row of rows) {
      const token = row.name.slice(SHARE_PREFIX.length);
      if (!TOKEN_RE.test(token)) continue;
      const val = obj(typeof row.value === 'string' ? safeJson(row.value) : row.value);
      const expiresAt = typeof val.expiresAt === 'number' ? val.expiresAt : null;
      if (expiresAt !== null && expiresAt <= nowSec) continue;
      const turns = Array.isArray(val.turns) ? val.turns : [];
      out.push({
        token,
        url: `/share/${token}`,
        title: str(val.title) || 'Covey 对话分享',
        ...(str(val.subtitle) ? { subtitle: str(val.subtitle) } : {}),
        turns_count: turns.length,
        created_at: typeof val.createdAt === 'number' ? val.createdAt : 0,
        expires_at: expiresAt,
      });
    }
    return out;
  }

  async remove(token: string): Promise<boolean> {
    if (!TOKEN_RE.test(token)) return false;
    const key = SHARE_PREFIX + token;
    const res = await this.db.execute(sql`delete from sync_state where name = ${key} returning 1 as n`);
    return asRows<{ n: number }>(res).length > 0;
  }

  async read(token: string): Promise<{ status: 'ok'; share: StoredShare } | { status: 'missing' } | { status: 'expired' }> {
    if (!TOKEN_RE.test(token)) return { status: 'missing' };
    const key = SHARE_PREFIX + token;
    const res = await this.db.execute(sql`select value from sync_state where name = ${key}`);
    const row = asRows<{ value: unknown }>(res)[0];
    if (!row) return { status: 'missing' };
    const val = obj(typeof row.value === 'string' ? safeJson(row.value) : row.value);
    const nowSec = Math.floor(Date.now() / 1000);
    const expiresAt = typeof val.expiresAt === 'number' ? val.expiresAt : null;
    if (expiresAt !== null && expiresAt <= nowSec) {
      await this.db.execute(sql`delete from sync_state where name = ${key}`);
      return { status: 'expired' };
    }
    const turns = Array.isArray(val.turns) ? (val.turns as ShareTurn[]) : [];
    return {
      status: 'ok',
      share: {
        token,
        title: str(val.title) || 'Covey 对话分享',
        ...(str(val.subtitle) ? { subtitle: str(val.subtitle) } : {}),
        turns,
        theme: val.theme === 'dark' ? 'dark' : 'light',
        createdAt: typeof val.createdAt === 'number' ? val.createdAt : nowSec,
        expiresAt,
      },
    };
  }
}
