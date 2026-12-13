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

/* 等回执时刷新不重复提交：网页按站点、账号和这张图记下那一单，回来接着等原 op_id（UsageReportStudio + usageReportDm） */

const fakeLocalStorage = () => {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => void m.set(k, String(v)),
    removeItem: (k) => void m.delete(k),
    raw: m,
  };
};

test('等回执的那一单按站点、账号、图的摘要记下：同一张图只留最新一单，换账号看不到，等满标成可能已发出，有结论就删', async () => {
  const ls = fakeLocalStorage();
  globalThis.window = { localStorage: ls };
  try {
    const D = await import('../client/src/cv/usageReportDm.ts');
    const svgA = '<svg><text>日报 12.5 小时</text></svg>';
    const svgB = '<svg><text>日报 12.5 小时</text><text>匿名</text></svg>';
    assert.equal(D.posterDigest(svgA), D.posterDigest(svgA), '同一张图摘要不变');
    assert.notEqual(D.posterDigest(svgA), D.posterDigest(svgB), '隐藏姓名、改名后是另一张图');

    const site = 'https://covey.example/app/demo';
    const req = (opId) => D.buildUsageReportDmRequest(opId, picture());
    const now = Date.now();
    D.rememberDmPending({ site, who: 'who-1', digest: D.posterDigest(svgA), req: req('dm-1'), at: now });
    D.rememberDmPending({ site, who: 'who-2', digest: D.posterDigest(svgA), req: req('dm-other'), at: now });
    // 刷新后：同站点同账号读得到原来那单（op_id 和发出时间都在）
    const mine = D.dmPendingOf(site, 'who-1', now + 1000);
    assert.equal(mine.length, 1);
    assert.equal(mine[0].req.op_id, 'dm-1');
    assert.equal(mine[0].at, now);
    assert.deepEqual(mine[0].req.payload, { files: [picture()] });
    assert.deepEqual(D.dmPendingOf('https://other.example', 'who-1', now).map((e) => e.req.op_id), [], '别的站点看不到');
    assert.deepEqual(D.dmPendingOf(site, 'who-2', now).map((e) => e.req.op_id), ['dm-other'], '别的账号各记各的');

    // 等满还没确认：留着记录，标成可能已发出
    D.markDmUnconfirmed(site, 'who-1', 'dm-1');
    assert.equal(D.dmPendingOf(site, 'who-1', now).at(0).unconfirmed, true);
    // 明确再发一次：同一张图换成新的一单
    D.rememberDmPending({ site, who: 'who-1', digest: D.posterDigest(svgA), req: req('dm-2'), at: now + 2000 });
    assert.deepEqual(D.dmPendingOf(site, 'who-1', now + 2000).map((e) => [e.req.op_id, Boolean(e.unconfirmed)]), [['dm-2', false]]);
    // 有了结论就删；30 分钟以上的不算
    D.forgetDmPending(site, 'who-1', 'dm-2');
    assert.deepEqual(D.dmPendingOf(site, 'who-1', now + 3000), []);
    assert.deepEqual(D.dmPendingOf(site, 'who-2', now + D.DM_PENDING_KEEP_MS), [], '超过 30 分钟按没有记录处理');
    // 记录坏了不影响发送
    ls.setItem(D.DM_PENDING_KEY, '{坏了');
    assert.deepEqual(D.dmPendingOf(site, 'who-1', now), []);
  } finally {
    delete globalThis.window;
  }
});

test('战报页接线：发出前先记下这一单，刷新或别的标签页回来按原 op_id 接着等（resumeOp），同一张图在等或可能已发出时普通点击不再发', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync(new URL('../client/src/cv/UsageReportStudio.tsx', import.meta.url), 'utf8');
  const send = src.slice(src.indexOf('const handleSendFeishu'), src.indexOf('// 仅在没有任何缓存数据时'));
  assert.ok(send.indexOf('rememberDmPending(entry)') > 0 && send.indexOf('rememberDmPending(entry)') < send.indexOf('await sendOp(req, qc'), '发出前先记下');
  assert.match(send, /if \(prior && !\(again && prior\.unconfirmed\)\) \{/u, '这张图已有一单就不新发，只有明确再发一次才换新 op_id');
  assert.match(src, /void resumeOp\(qc, entry\.req, entry\.at\)\.then/u, '回来按原 op_id 和发出时间接着等');
  assert.match(src, /e\.key === DM_PENDING_KEY/u, '别的标签页发的也马上看到');
  assert.match(src, /onClick=\{\(\) => void handleSendFeishu\(false, true\)\}/u, '可能已发出时留着明确再发一次');
  assert.equal((src.match(/disabled=\{(?:!renderedPoster \|\| )?feishuLocked\}/gu) ?? []).length, 2, '页面和大图里的发到飞书都按同一把锁');
});
