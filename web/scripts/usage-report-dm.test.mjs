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

/* 一张图一单：上传前认领、上传完核对再发；等回执时刷新不重复提交，回来接着等原 op_id（UsageReportStudio + usageReportDm） */

const fakeLocalStorage = () => {
  const m = new Map();
  return {
    full: false,
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem(k, v) {
      if (this.full) throw Object.assign(new Error('QuotaExceededError'), { name: 'QuotaExceededError' });
      m.set(k, String(v));
    },
    removeItem: (k) => void m.delete(k),
    raw: m,
  };
};

test('一张图一单：上传前认领，同一张图别的页再点不认领；上传完核对还是自己的才写上发件请求；等满标成可能已发出，有结论就删', async () => {
  const ls = fakeLocalStorage();
  globalThis.window = { localStorage: ls };
  try {
    const D = await import('../client/src/cv/usageReportDm.ts');
    const svgA = '<svg><text>日报 12.5 小时</text></svg>';
    const svgB = '<svg><text>日报 12.5 小时</text><text>匿名</text></svg>';
    const digest = D.posterDigest(svgA);
    assert.equal(D.posterDigest(svgA), digest, '同一张图摘要不变');
    assert.notEqual(D.posterDigest(svgB), digest, '隐藏姓名、改名后是另一张图');

    const site = 'https://covey.example/app/demo';
    const req = (opId) => D.buildUsageReportDmRequest(opId, picture());
    const now = Date.now();
    const claim = (opId, owner, at = now, who = 'who-1', dg = digest) => D.claimDmPending({ site, who, digest: dg, opId, owner, at });

    // 甲认领、正在上传：乙同一张图点发送不认领，拿到甲那一单（按钮跟着它写上传中）
    assert.deepEqual(claim('dm-1', 'tab-a'), { ok: true, stored: true });
    const held = claim('dm-b', 'tab-b', now + 100);
    assert.equal(held.ok, false);
    assert.equal(held.holder.opId, 'dm-1');
    assert.equal(held.holder.req, undefined, '还在上传');
    assert.equal(claim('dm-other-who', 'tab-c', now, 'who-2').ok, true, '别的账号各记各的');
    assert.equal(claim('dm-other-pic', 'tab-b', now + 100, 'who-1', D.posterDigest(svgB)).ok, true, '换一张图照常发');
    D.forgetDmPending(site, 'who-1', 'dm-other-pic');

    // 甲上传完核对：还是自己的，写上发件请求、发出时间
    assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-b', req('dm-1'), now + 2000), false, '别人的认领不能顶着发');
    assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-a', req('dm-1'), now + 2000), true);
    const mine = D.dmPendingOf(site, 'who-1', now + 3000);
    assert.deepEqual(mine.map((e) => [e.opId, e.req?.op_id, e.at]), [['dm-1', 'dm-1', now + 2000]]);
    assert.deepEqual(mine[0].req.payload, { files: [picture()] });
    assert.deepEqual(D.dmPendingOf('https://other.example', 'who-1', now), [], '别的站点看不到');

    // 等满还没确认：留着记录，标成可能已发出；明确再发一次时先删旧单再认领
    D.markDmUnconfirmed(site, 'who-1', 'dm-1');
    assert.equal(D.dmPendingOf(site, 'who-1', now + 3000).at(0).unconfirmed, true);
    assert.equal(claim('dm-2', 'tab-a', now + 4000).ok, false, '可能已发出时普通点击不认领');
    D.forgetDmPending(site, 'who-1', 'dm-1');
    assert.equal(claim('dm-2', 'tab-a', now + 4000).ok, true);
    D.forgetDmPending(site, 'who-1', 'dm-2');
    assert.deepEqual(D.dmPendingOf(site, 'who-1', now + 5000), []);

    // 两页几乎同时认领（都先读到没有）：后写的盖掉先写的，先写的那页上传完核对不过、不发
    assert.equal(claim('dm-race-a', 'tab-a', now + 6000).ok, true);
    const stored = JSON.parse(ls.getItem(D.DM_PENDING_KEY));
    ls.setItem(D.DM_PENDING_KEY, JSON.stringify(stored.map((e) => (e.opId === 'dm-race-a' ? { ...e, opId: 'dm-race-b', owner: 'tab-b' } : e))));
    assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-a', req('dm-race-a'), now + 7000), false, '被盖掉的那页不发');
    assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-b', req('dm-race-b'), now + 7000), true);
    D.forgetDmPending(site, 'who-1', 'dm-race-b');

    // 认领了却一直没传完（那页关了、刷新了）：过 1 分钟别的页能认领；原来那页再传完也核对不过
    assert.equal(claim('dm-stuck', 'tab-a', now + 10_000).ok, true);
    assert.equal(claim('dm-next', 'tab-b', now + 10_000 + D.DM_UPLOAD_CLAIM_MS - 1).ok, false);
    assert.equal(claim('dm-next', 'tab-b', now + 10_000 + D.DM_UPLOAD_CLAIM_MS).ok, true);
    assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-a', req('dm-stuck'), now + 80_000), false);
    D.forgetDmPending(site, 'who-1', 'dm-next');

    // 浏览器存不下：这一页内存里照样锁着（提示别刷新），存得下以后一起写进去
    ls.full = true;
    const errors = [];
    const realError = console.error;
    console.error = (...a) => errors.push(a);
    try {
      assert.deepEqual(claim('dm-quota', 'tab-a', now + 90_000), { ok: true, stored: false });
      assert.equal(claim('dm-quota-2', 'tab-a', now + 90_001).ok, false, '这一页照样锁住同一张图');
      assert.equal(D.confirmDmClaim(site, 'who-1', 'tab-a', req('dm-quota'), now + 91_000), true);
      assert.equal(D.dmPendingOf(site, 'who-1', now + 92_000).at(0).req.op_id, 'dm-quota');
    } finally {
      console.error = realError;
    }
    assert.ok(errors.length > 0, '存不下记一条日志');
    assert.match(D.DM_UNSAVED_TEXT, /别刷新/u);
    ls.full = false;
    D.markDmUnconfirmed(site, 'who-1', 'dm-quota');
    assert.equal(JSON.parse(ls.getItem(D.DM_PENDING_KEY)).find((e) => e.opId === 'dm-quota')?.unconfirmed, true, '存得下以后补写进去');
    D.forgetDmPending(site, 'who-1', 'dm-quota');

    // 30 分钟以上的不算；记录坏了不影响发送
    assert.deepEqual(D.dmPendingOf(site, 'who-2', now + D.DM_UPLOAD_CLAIM_MS), [], '认领了 1 分钟还没传完按没有处理');
    console.error = () => {};
    try {
      ls.setItem(D.DM_PENDING_KEY, '{坏了');
      assert.deepEqual(D.dmPendingOf(site, 'who-1', now), []);
    } finally {
      console.error = realError;
    }
  } finally {
    delete globalThis.window;
  }
});

test('战报页接线：上传前认领、上传完核对再发；POST 说不准时按原 op_id 接着查；回来接着等、按 op_id 共用一份等待；提示跟着图', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync(new URL('../client/src/cv/UsageReportStudio.tsx', import.meta.url), 'utf8');
  const send = src.slice(src.indexOf('const handleSendFeishu'), src.indexOf('// 仅在没有任何缓存数据时'));
  const at = (needle) => {
    const i = send.indexOf(needle);
    assert.ok(i > 0, `找不到 ${needle}`);
    return i;
  };
  assert.ok(at('claimDmPending({ site, who, digest, opId, owner: DM_OWNER') < at('await uploadPngParts('), '上传前先认领');
  assert.ok(at('confirmDmClaim(site, who, DM_OWNER, req, sentAt)') < at('await sendOp(req, qc'), '上传完核对归属再发');
  assert.match(send, /if \(!claim\.stored\) reportOutcome\('warn', DM_UNSAVED_TEXT/u, '存不下时提示别刷新');
  assert.match(
    send,
    /if \(!sendUncertain\(res\)\) return res;\n\s+if \(mountedRef\.current\) setExportBusy\('feishu-wait'\);\n\s+return resumeOp\(qc, req, sentAt\);/u,
    'POST 说不准时按原 op_id 接着查，按钮换成发送中',
  );
  assert.match(send, /if \(scoped && !posted\) forgetDmPending\(site, who, opId\);/u, '上传没成功放开认领');
  assert.match(send, /if \(prior && !\(again && prior\.unconfirmed\)\) \{/u, '这张图已有一单就不新发，只有明确再发一次才换新 op_id');
  assert.match(src, /const dmTracks = new Map<string, Promise<OpResult>>\(\);/u, '按 op_id 共用一份等待');
  assert.match(src, /if \(dmTracks\.get\(entry\.opId\) === p\) dmTracks\.delete\(entry\.opId\);/u, '有了结果就删');
  assert.match(src, /void watchDm\(entry, \(\) => resumeOp\(qc, req, entry\.at\), false\);/u, '回来按原 op_id 和发出时间接着等');
  assert.match(src, /watchingDmRef\.current\.delete\(entry\.opId\);\n    if \(!mountedRef\.current\) return;/u, '离开页面只是不再显示');
  assert.match(src, /notice && \(!notice\.digest \|\| notice\.digest === shownDigest\)/u, '结果提示只在那张图下面显示');
  assert.match(src, /e\.key === DM_PENDING_KEY/u, '别的标签页发的也马上看到');
  assert.match(src, /onClick=\{\(\) => void handleSendFeishu\(false, true\)\}/u, '可能已发出时留着明确再发一次');
  assert.equal((src.match(/disabled=\{(?:!renderedPoster \|\| )?feishuLocked\}/gu) ?? []).length, 2, '页面和大图里的发到飞书都按同一把锁');
});
