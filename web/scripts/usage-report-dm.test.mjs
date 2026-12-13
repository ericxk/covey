// 战报图一键发到飞书私聊（数据约定 v104，usage_report_dm）：网页服务端只放行恰好一张传完的 PNG、不超过 10 MB，
// 不带话题和专项；落库前再查上传表里这张图传完、没过期、记的类型和大小对；同一个 op_id 第二次发回 409。
// 发到哪、文件头是不是 PNG 由 Covey 定（tests/test_web_report_dm.py）。
import assert from 'node:assert/strict';
import test from 'node:test';
import { CONTRACT_VERSION, OUTBOX_KINDS, USAGE_REPORT_PNG_MAX_BYTES } from '../shared/api.interface.ts';
import { checkOutbox, usageReportDmShape } from '../server/modules/workbench/workbench.outbox-check.ts';

const ID = 'a'.repeat(32);
const picture = (extra = {}) => ({ id: ID, name: 'covey-日报-2026-12-13.png', mime: 'image/png', size: 1_600_000, ...extra });

test('数据约定升到 v104，发件多 usage_report_dm，名字放得进发件表 kind 列（varchar(16)）', () => {
  assert.equal(CONTRACT_VERSION, 104);
  assert.ok(OUTBOX_KINDS.includes('usage_report_dm'));
  assert.ok('usage_report_dm'.length <= 16);
  assert.equal(USAGE_REPORT_PNG_MAX_BYTES, 10 * 1024 * 1024);
});

test('放行恰好一张 PNG，存进发件箱的 files 只留 id、name、mime、size', () => {
  const payload = { files: [{ ...picture(), extra: 'x' }] };
  checkOutbox('usage_report_dm', payload, { op_id: 'dm1', kind: 'usage_report_dm' });
  assert.deepEqual(payload.files, [picture()]);
  assert.deepEqual(usageReportDmShape({ files: [picture({ size: USAGE_REPORT_PNG_MAX_BYTES })] }, '', ''),
    { files: [picture({ size: USAGE_REPORT_PNG_MAX_BYTES })] });
});

test('带话题或专项、多带别的键、不是恰好一张、不是 PNG、超过上限、编号或名字不对都打回', () => {
  const check = (payload, req = {}) => () => checkOutbox('usage_report_dm', payload, { op_id: 'dm', kind: 'usage_report_dm', ...req });
  assert.throws(check({ files: [picture()] }, { topic_key: 't1' }), /不带 topic_key、project_key/u);
  assert.throws(check({ files: [picture()] }, { project_key: 'p01ui001' }), /不带 topic_key、project_key/u);
  assert.throws(check({ files: [picture()], caption: '发群配文' }), /usage_report_dm 不认识 caption/u);
  assert.throws(check({}), /一次只发一张战报图/u);
  assert.throws(check({ files: [] }), /一次只发一张战报图/u);
  assert.throws(check({ files: [picture(), picture({ id: 'b'.repeat(32) })] }), /一次只发一张战报图/u);
  assert.throws(check({ files: picture() }), /一次只发一张战报图/u);
  assert.throws(check({ files: [picture({ mime: 'image/jpeg' })] }), /战报图要是 PNG/u);
  assert.throws(check({ files: [picture({ mime: undefined })] }), /战报图要是 PNG/u);
  assert.throws(check({ files: [picture({ size: USAGE_REPORT_PNG_MAX_BYTES + 1 })] }), /不能超过 10 MB/u);
  assert.throws(check({ files: [picture({ size: 0 })] }), /不能超过 10 MB/u);
  assert.throws(check({ files: [picture({ size: 1.5 })] }), /不能超过 10 MB/u);
  assert.throws(check({ files: [picture({ id: '../x' })] }), /附件 id 不合法/u);
  assert.throws(check({ files: [picture({ name: '' })] }), /文件名不合法/u);
});

/** 记下每条 SQL 的假库：上传表按 upload 回一行（或不回），插入发件箱时同一个 op_id 第二次不回行（on conflict do nothing） */
async function storeWith(upload) {
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const seen = [];
  const taken = new Set();
  const db = {
    execute: async (q) => {
      const { sql, params } = dialect.sqlToQuery(q);
      seen.push({ sql, params });
      if (/from uploads/u.test(sql)) return upload.row ? [upload.row] : [];
      if (/^insert into outbox/u.test(sql.trim())) {
        const opId = params[0];
        if (taken.has(opId)) return [];
        taken.add(opId);
        return [{ seq: taken.size, op_id: opId, state: 'new' }];
      }
      return [];
    },
  };
  return { store: new OutboxStore(db), seen, inserted: () => seen.filter((x) => /^insert into outbox/u.test(x.sql.trim())) };
}

test('落库前查上传表：没传完或过期、记的不是 PNG 或超过上限都整单打回，不写发件箱', async () => {
  const upload = { row: null };
  const { store, seen, inserted } = await storeWith(upload);
  const req = (opId) => ({ op_id: opId, kind: 'usage_report_dm', payload: { files: [picture()] } });
  await assert.rejects(store.addOutbox(req('dm-gone')), /战报图没传完或已过期，重新发一次/u);
  const asked = seen.find((x) => /from uploads/u.test(x.sql));
  assert.match(asked.sql, /where id = \$1 and done and expires_at > now\(\)/u);
  assert.deepEqual(asked.params, [ID]);
  upload.row = { mime: 'image/jpeg', size: '1600000' };
  await assert.rejects(store.addOutbox(req('dm-jpeg')), /战报图要是不超过 10 MB 的 PNG/u);
  upload.row = { mime: 'image/png', size: String(USAGE_REPORT_PNG_MAX_BYTES + 1) };
  await assert.rejects(store.addOutbox(req('dm-big')), /战报图要是不超过 10 MB 的 PNG/u);
  assert.equal(inserted().length, 0);
});

test('传完的 PNG 写进发件箱；同一个 op_id 再发回 409，不会写第二条', async () => {
  const { store, inserted } = await storeWith({ row: { mime: 'image/png', size: '1600000' } });
  const req = { op_id: 'dm-ok', kind: 'usage_report_dm', payload: { files: [picture()] } };
  const row = await store.addOutbox(structuredClone(req));
  assert.deepEqual(row, { seq: 1, op_id: 'dm-ok', state: 'new' });
  const [{ params }] = inserted();
  assert.deepEqual(JSON.parse(params.at(-1)), { files: [picture()] });
  await assert.rejects(store.addOutbox(structuredClone(req)), (e) => e?.status === 409);
  assert.equal(inserted().length, 2, '第二次也只是 on conflict do nothing，没有新行');
});
