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

const DM_SITE = 'https://covey.example/app/demo';
const tick = () => new Promise((r) => setImmediate(r));
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

/** 换掉 navigator（Node 24 自带 navigator.locks；value 为 {} 时就是没有锁的浏览器），跑完换回来 */
async function withNavigator(value, fn) {
  const real = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  Object.defineProperty(globalThis, 'navigator', { value, configurable: true });
  try {
    return await fn();
  } finally {
    Object.defineProperty(globalThis, 'navigator', real);
  }
}

/** 一页的 localStorage 和 usageReportDm 模块（几个“标签页”在一个进程里共用模块，靠 owner 区分） */
async function dmWorld() {
  const ls = fakeLocalStorage();
  globalThis.window = { localStorage: ls };
  const D = await import('../client/src/cv/usageReportDm.ts');
  const now = Date.now();
  const req = (opId) => D.buildUsageReportDmRequest(opId, picture());
  const claim = (opId, owner, at = now, who = 'who-1', digest = 'pic-1') => D.claimDmPending({ site: DM_SITE, who, digest, opId, owner, at });
  const confirm = (opId, owner, at, who = 'who-1') => D.confirmDmClaim(DM_SITE, who, owner, req(opId), at);
  const stored = () => JSON.parse(ls.getItem(D.DM_PENDING_KEY) ?? '[]');
  return { D, ls, now, req, claim, confirm, stored };
}

test('一张图一单：上传前认领，同一张图别的页再点不认领；上传完核对还是自己的才写上发件请求；等满标成可能已发出，有结论就删', async () => {
  const { D, ls, now, req, claim, confirm, stored } = await dmWorld();
  try {
    const svgA = '<svg><text>日报 12.5 小时</text></svg>';
    const svgB = '<svg><text>日报 12.5 小时</text><text>匿名</text></svg>';
    assert.equal(D.posterDigest(svgA), D.posterDigest(svgA), '同一张图摘要不变');
    assert.notEqual(D.posterDigest(svgB), D.posterDigest(svgA), '隐藏姓名、改名后是另一张图');

    // 甲认领、正在上传：乙同一张图点发送不认领，拿到甲那一单（按钮跟着它写上传中）
    assert.deepEqual(await claim('dm-1', 'tab-a'), { ok: true, stored: true });
    const held = await claim('dm-b', 'tab-b', now + 100);
    assert.equal(held.ok, false);
    assert.equal(held.holder.opId, 'dm-1');
    assert.equal(held.holder.req, undefined, '还在上传');
    assert.equal((await claim('dm-other-who', 'tab-c', now, 'who-2')).ok, true, '别的账号各记各的');
    assert.equal((await claim('dm-other-pic', 'tab-b', now + 100, 'who-1', 'pic-2')).ok, true, '换一张图照常发');
    assert.equal(await D.forgetDmPending(DM_SITE, 'who-1', 'dm-other-pic'), true);

    // 甲上传完核对：还是自己的，写上发件请求、发出时间
    assert.deepEqual(await confirm('dm-1', 'tab-b', now + 2000), { mine: false, stored: true }, '别人的认领不能顶着发');
    assert.deepEqual(await confirm('dm-1', 'tab-a', now + 2000), { mine: true, stored: true });
    const mine = D.dmPendingOf(DM_SITE, 'who-1', now + 3000);
    assert.deepEqual(mine.map((e) => [e.opId, e.req?.op_id, e.at]), [['dm-1', 'dm-1', now + 2000]]);
    assert.deepEqual(mine[0].req.payload, { files: [picture()] });
    assert.deepEqual(D.dmPendingOf('https://other.example', 'who-1', now), [], '别的站点看不到');

    // 等满还没确认：留着记录，标成可能已发出；明确再发一次时先删旧单再认领
    assert.equal(await D.markDmUnconfirmed(DM_SITE, 'who-1', 'dm-1'), true);
    assert.equal(D.dmPendingOf(DM_SITE, 'who-1', now + 3000).at(0).unconfirmed, true);
    assert.equal((await claim('dm-2', 'tab-a', now + 4000)).ok, false, '可能已发出时普通点击不认领');
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-1');
    assert.equal((await claim('dm-2', 'tab-a', now + 4000)).ok, true);
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-2');
    assert.deepEqual(D.dmPendingOf(DM_SITE, 'who-1', now + 5000), []);

    // 两页同时认领同一张图：navigator.locks 让它们排队，只有先排上的那页认领到
    const both = await Promise.all([claim('dm-race-a', 'tab-a', now + 6000), claim('dm-race-b', 'tab-b', now + 6000)]);
    assert.deepEqual(both.map((c) => c.ok), [true, false]);
    assert.equal(both[1].holder.opId, 'dm-race-a');
    // 认领被不走锁的写入盖掉了（旧版本页面）：被盖掉的那页上传完核对不过、不发
    ls.setItem(D.DM_PENDING_KEY, JSON.stringify(stored().map((e) => (e.opId === 'dm-race-a' ? { ...e, opId: 'dm-race-b', owner: 'tab-b' } : e))));
    assert.equal((await confirm('dm-race-a', 'tab-a', now + 7000)).mine, false, '被盖掉的那页不发');
    assert.equal((await confirm('dm-race-b', 'tab-b', now + 7000)).mine, true);
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-race-b');

    // 认领了却一直没传完、那页也不在了（没拿着发送锁）：过 1 分钟别的页能认领；原来那页再传完也核对不过
    assert.equal((await claim('dm-stuck', 'tab-a', now + 10_000)).ok, true);
    assert.equal((await claim('dm-next', 'tab-b', now + 10_000 + D.DM_UPLOAD_CLAIM_MS - 1)).ok, false);
    assert.equal((await claim('dm-next', 'tab-b', now + 10_000 + D.DM_UPLOAD_CLAIM_MS)).ok, true);
    assert.equal((await confirm('dm-stuck', 'tab-a', now + 80_000)).mine, false);
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-next');

    // 同一站点、账号、同一张图一把发送锁：一页拿着，别的页马上抢不到（不排队），不管那页存没存下记录、认领在别的页看来过没过期
    const pic = { site: DM_SITE, who: 'who-1', digest: 'pic-1' };
    const holdA = await D.holdDmPicture(pic);
    assert.equal(holdA.ok, true);
    assert.deepEqual(await D.holdDmPicture(pic), { ok: false }, '同一张图别的页抢不到');
    assert.equal(await D.dmSenderState(pic), 'busy');
    for (const other of [{ ...pic, digest: 'pic-2' }, { ...pic, who: 'who-2' }, { ...pic, site: 'https://other.example' }]) {
      const h = await D.holdDmPicture(other);
      assert.equal(h.ok, true, '换一张图、别的账号、别的站点各拿各的');
      h.release();
    }
    holdA.release();
    await pause(20);
    assert.equal(await D.dmSenderState(pic), 'idle');
    const holdB = await D.holdDmPicture(pic);
    assert.equal(holdB.ok, true, '发起页有了结果（或关了）别的页才拿得到');
    holdB.release();
    await pause(20);

    // 浏览器存不下：认领、核对都告诉页面没存进去（页面据此不发，见战报页接线）；这一页内存里照样锁着，存得下以后一起写进去
    ls.full = true;
    const errors = [];
    const realError = console.error;
    console.error = (...a) => errors.push(a);
    try {
      assert.deepEqual(await claim('dm-quota', 'tab-a', now + 190_000), { ok: true, stored: false });
      assert.equal((await claim('dm-quota-2', 'tab-a', now + 190_001)).ok, false, '这一页照样锁住同一张图');
      assert.deepEqual(await confirm('dm-quota', 'tab-a', now + 191_000), { mine: true, stored: false });
      assert.equal(D.dmPendingOf(DM_SITE, 'who-1', now + 192_000).at(0).req.op_id, 'dm-quota');
      assert.equal(await D.markDmUnconfirmed(DM_SITE, 'who-1', 'dm-quota'), false, '标成可能已发出也存不进');
    } finally {
      console.error = realError;
    }
    assert.ok(errors.length > 0, '存不下记一条日志');
    assert.equal(D.DM_UNSAVED_TEXT, undefined, '存不下就不发，不再有“照发、别刷新”的提示');
    ls.full = false;
    assert.equal(await D.markDmUnconfirmed(DM_SITE, 'who-1', 'dm-quota'), true);
    assert.equal(stored().find((e) => e.opId === 'dm-quota')?.unconfirmed, true, '存得下以后补写进去');
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-quota');

    // 认领写进去了，写上发件请求那一次才存不进（第二次写失败）：核对照样算自己的，但要告诉页面没存进去
    assert.equal((await claim('dm-write2', 'tab-a', now + 200_000)).ok, true);
    ls.full = true;
    console.error = () => {};
    try {
      assert.deepEqual(await confirm('dm-write2', 'tab-a', now + 201_000), { mine: true, stored: false });
    } finally {
      console.error = realError;
    }
    assert.equal(stored().find((e) => e.opId === 'dm-write2')?.req, undefined, '库里还只有上传时的认领');
    ls.full = false;
    await D.forgetDmPending(DM_SITE, 'who-1', 'dm-write2');

    // 30 分钟以上的不算；记录坏了不影响发送
    assert.deepEqual(D.dmPendingOf(DM_SITE, 'who-2', now + D.DM_UPLOAD_CLAIM_MS), [], '认领了 1 分钟还没传完按没有处理');
    console.error = () => {};
    try {
      ls.setItem(D.DM_PENDING_KEY, '{坏了');
      assert.deepEqual(D.dmPendingOf(DM_SITE, 'who-1', now), []);
    } finally {
      console.error = realError;
    }
  } finally {
    delete globalThis.window;
  }
});

test('没有 navigator.locks：认领、核对写完隔一会儿再读一遍；别的页在读和写之间插进来盖掉时，被盖掉的那页不发', async () => {
  await withNavigator({}, async () => {
    const { D, ls, now, claim, confirm, stored } = await dmWorld();
    try {
      assert.equal(await D.dmSenderState({ site: DM_SITE, who: 'who-1', digest: 'pic-1' }), 'unknown');
      assert.deepEqual({ ...(await D.holdDmPicture({ site: DM_SITE, who: 'who-1', digest: 'pic-1' })), release: undefined }, { ok: true, release: undefined },
        '没有锁可用：照常往下走，但页面要知道存不下记录就不能发');
      // 甲认领：写完隔一会儿再读，这期间乙（先读到没人认领）把自己的认领写了进去：甲不算认领到，拿到乙那一单
      const pa = claim('fb-a', 'tab-a', now);
      await tick();
      ls.setItem(D.DM_PENDING_KEY, JSON.stringify([{ site: DM_SITE, who: 'who-1', digest: 'pic-1', opId: 'fb-b', owner: 'tab-b', at: now }]));
      const a = await pa;
      assert.equal(a.ok, false);
      assert.equal(a.holder.opId, 'fb-b');
      assert.deepEqual(stored().map((e) => e.opId), ['fb-b']);

      // 乙上传完核对：写上发件请求后隔一会儿再读，这期间甲（时钟快，读到乙的认领已过期）把自己的认领写了进去，
      // 盖掉了乙刚写上的发件请求：乙核对不过、不发；甲接着核对通过，只有一页发
      const pb = confirm('fb-b', 'tab-b', now + 1000);
      await tick();
      const late = { site: DM_SITE, who: 'who-1', digest: 'pic-1', opId: 'fb-c', owner: 'tab-c', at: now + D.DM_UPLOAD_CLAIM_MS + 1000 };
      ls.setItem(D.DM_PENDING_KEY, JSON.stringify([late]));
      assert.deepEqual(await pb, { mine: false, stored: true });
      assert.deepEqual(await confirm('fb-c', 'tab-c', now + D.DM_UPLOAD_CLAIM_MS + 2000), { mine: true, stored: true });

      // 没人插进来时照常认领到
      await D.forgetDmPending(DM_SITE, 'who-1', 'fb-c');
      assert.deepEqual(await claim('fb-d', 'tab-a', now + 3000), { ok: true, stored: true });
      assert.deepEqual(await confirm('fb-d', 'tab-a', now + 4000), { mine: true, stored: true });
    } finally {
      delete globalThis.window;
    }
  });
});

test('拿着发送锁也存不下发送记录：认领那一步就停、放开认领，记录里不留这一单；别的页再点也一样停，不会等前一页放锁后再发一次。发出去以后才存不下的，库里那条还带着发件请求', async () => {
  const { D, ls, now, claim, confirm, stored } = await dmWorld();
  const realError = console.error;
  console.error = () => {};
  try {
    const pic = { site: DM_SITE, who: 'who-1', digest: 'pic-1' };
    ls.full = true;
    // 甲、乙先后点：都拿得到锁（前一页放了），认领都存不进，照战报页的做法放开认领、放锁，谁都不上传
    for (const [opId, owner, at] of [['q-a', 'tab-a', now], ['q-b', 'tab-b', now + 61_000]]) {
      const hold = await D.holdDmPicture(pic);
      assert.equal(hold.ok, true);
      assert.deepEqual(await claim(opId, owner, at), { ok: true, stored: false });
      await D.forgetDmPending(DM_SITE, 'who-1', opId);
      hold.release();
      await pause(20);
      assert.deepEqual(D.dmPendingOf(DM_SITE, 'who-1', at + 1), [], `${owner} 不发也不留这一单`);
    }
    ls.full = false;
    // 认领存进去了、写上发件请求那一次存不进：页面同样在 POST 前停、放开认领
    assert.equal((await claim('q-c', 'tab-a', now + 70_000)).ok, true);
    ls.full = true;
    assert.deepEqual(await confirm('q-c', 'tab-a', now + 71_000), { mine: true, stored: false });
    await D.forgetDmPending(DM_SITE, 'who-1', 'q-c');
    ls.full = false;
    await D.forgetDmPending(DM_SITE, 'who-1', 'q-c');
    assert.deepEqual(stored(), []);
    // 发件请求存进去以后，等满标成可能已发出那一步才存不进：库里那条还带着发件请求，别的页、刷新后的这一页认得出，只会接着等
    assert.equal((await claim('q-d', 'tab-a', now + 80_000)).ok, true);
    assert.deepEqual(await confirm('q-d', 'tab-a', now + 81_000), { mine: true, stored: true });
    ls.full = true;
    assert.equal(await D.markDmUnconfirmed(DM_SITE, 'who-1', 'q-d'), false);
    assert.equal(stored().find((e) => e.opId === 'q-d')?.req?.op_id, 'q-d');
    ls.full = false;
    await D.forgetDmPending(DM_SITE, 'who-1', 'q-d');
  } finally {
    console.error = realError;
    delete globalThis.window;
  }
});

test('别的页接着等一单：发起页还拿着发送锁时不查、不动记录（POST 慢过 10 秒、时钟快 61 秒都一样），它放开后照记录和回执办', async () => {
  const { D, now, claim, confirm, stored } = await dmWorld();
  try {
    let calls = 0;
    const notThere = async () => {
      calls += 1;
      return { phase: 'unsent', message: '请求没送到，可以重新发', status: 404 };
    };
    const sent = async (opId, owner) => {
      const hold = await D.holdDmPicture({ site: DM_SITE, who: 'who-1', digest: 'pic-1' });
      assert.equal(hold.ok, true);
      assert.equal((await claim(opId, owner, now)).ok, true);
      assert.equal((await confirm(opId, owner, now + 1000)).mine, true);
      return { release: hold.release, entry: D.dmPendingOf(DM_SITE, 'who-1', now + 2000).find((e) => e.opId === opId) };
    };

    // 甲的 POST 还在路上：乙接着等时不去查（查也是查无此单），记录一直在、按钮一直锁着
    const a = await sent('f-1', 'tab-a');
    const following = D.followDmPending(a.entry, notThere);
    await pause(60);
    assert.equal(calls, 0, '发起页还在提交，不去查');
    assert.deepEqual(stored().map((e) => e.opId), ['f-1'], '记录不动');
    // 甲的 POST 回来、办好了：甲删掉记录再放开锁；乙什么都不用做
    await D.forgetDmPending(DM_SITE, 'who-1', 'f-1');
    a.release();
    assert.equal(await following, null);
    assert.equal(calls, 0);

    // 甲等满没确认：标成可能已发出再放开；乙也什么都不用做（按钮显示可能已发出，只留明确再发一次）
    const b = await sent('f-2', 'tab-a');
    const followB = D.followDmPending(b.entry, notThere);
    await D.markDmUnconfirmed(DM_SITE, 'who-1', 'f-2');
    b.release();
    assert.equal(await followB, null);
    await D.forgetDmPending(DM_SITE, 'who-1', 'f-2');

    // 甲在 POST 回来之前关了页面（锁自动放开，记录还在）：乙接着按原单查，查无此单（满 10 秒，由 resumeOp 判）才算没送到
    const c = await sent('f-3', 'tab-a');
    const followC = D.followDmPending(c.entry, notThere);
    c.release();
    assert.deepEqual(await followC, { phase: 'unsent', message: '请求没送到，可以重新发', status: 404 });
    assert.equal(calls, 1);
    // 发起页早就不在了（刷新前发的）：直接照查的结果办
    assert.deepEqual(await D.followDmPending(c.entry, async () => ({ phase: 'done', message: '' })), { phase: 'done', message: '' });
    await D.forgetDmPending(DM_SITE, 'who-1', 'f-3');

    // 认不出发起页还在不在（没有 navigator.locks）：查无此单不当没送到，按等满没确认处理
    await withNavigator({}, async () => {
      assert.deepEqual(await D.followDmPending(c.entry, notThere), { phase: 'timeout', message: '' });
      assert.deepEqual(await D.followDmPending(c.entry, async () => ({ phase: 'failed', message: '拒收' })), { phase: 'failed', message: '拒收' });
    });
  } finally {
    delete globalThis.window;
  }
});

test('战报页接线：先拿这张图的发送锁再认领，抢不到马上说；上传完核对再发、有了结果才放锁；存不下就不发（有没有锁都一样）；POST 说不准时按原 op_id 接着查；别的页接着等时跟着发起页；提示跟着图', async () => {
  const { readFileSync } = await import('node:fs');
  const src = readFileSync(new URL('../client/src/cv/UsageReportStudio.tsx', import.meta.url), 'utf8');
  const send = src.slice(src.indexOf('const handleSendFeishu'), src.indexOf('// 仅在没有任何缓存数据时'));
  const at = (needle) => {
    const i = send.indexOf(needle);
    assert.ok(i > 0, `找不到 ${needle}`);
    return i;
  };
  assert.ok(at('const hold = await holdDmPicture({ site, who, digest });') < at('await claimDmPending({ site, who, digest, opId, owner: DM_OWNER'), '先拿这张图的发送锁再认领');
  assert.match(send, /if \(!hold\.ok\) \{\n\s+if \(mountedRef\.current\) reportOutcome\('warn', DM_BUSY_TEXT, fromLightbox, digest\);\n\s+return;/u, '抢不到马上说另一个页面在发，不排队');
  // 认领、写发件请求哪一次存不下都不发，拿着发送锁也一样：锁放开后别的页只认记录，认不出这张图发过
  assert.doesNotMatch(send, /needStore|hold\.locked/u, '存不下就停，不看有没有锁');
  assert.ok(at('await claimDmPending(') < at('if (!claim.stored) {') && at('if (!claim.stored) {') < at('await uploadPngParts('), '认领存不下，上传前就停');
  assert.ok(at('await confirmDmClaim(') < at('if (!confirmed.stored) {') && at('if (!confirmed.stored) {') < at('await sendOp(req, qc'), '发件请求存不下，POST 前停');
  assert.equal((send.match(/if \(!(?:claim|confirmed)\.stored\) \{\n\s+await forgetDmPending\(site, who, opId\);\n\s+reloadDmPending\(\);\n\s+if \(mountedRef\.current\) reportOutcome\('err', DM_NO_STORE_TEXT, fromLightbox, digest\);\n\s+return;/gu) ?? []).length, 2,
    '两处都放开认领、明确说没发和为什么');
  assert.ok(at('await claimDmPending({ site, who, digest, opId, owner: DM_OWNER') < at('await uploadPngParts('), '上传前先认领');
  assert.ok(at('await confirmDmClaim(site, who, DM_OWNER, req, sentAt)') < at('await sendOp(req, qc'), '上传完核对归属再发');
  assert.ok(at('await watching;') < at('release();'), '有了结果（记录改好）才放开发送锁');
  assert.match(send, /\} finally \{\n\s+\/\/ [^\n]+\n\s+release\(\);/u, '放锁在 finally 里，中途出错、提前返回都会放');
  assert.doesNotMatch(src, /DM_UNSAVED_TEXT/u, '不再有存不下照发、提示别刷新的路子');
  assert.match(send, /reportOutcome\('warn', DM_BUSY_TEXT/u, '别的页还在提交时说一句');
  assert.match(send, /return sendUncertain\(res\) \? resumeOp\(qc, req, sentAt\) : res;/u, 'POST 说不准时按原 op_id 接着查');
  assert.ok(at("setExportBusy('feishu-wait')") < at('await sendOp(req, qc'), '核对完、发出前按钮就写发送中');
  assert.match(send, /if \(scoped && !posted\) await forgetDmPending\(site, who, opId\);/u, '上传没成功放开认领');
  assert.match(send, /if \(prior && !\(again && prior\.unconfirmed\)\) \{/u, '这张图已有一单就不新发，只有明确再发一次才换新 op_id');
  assert.match(src, /const dmTracks = new Map<string, Promise<OpResult \| null>>\(\);/u, '按 op_id 共用一份等待');
  assert.match(src, /if \(dmTracks\.get\(entry\.opId\) === p\) dmTracks\.delete\(entry\.opId\);/u, '有了结果就删');
  assert.match(src, /if \(res\.phase === 'timeout'\) await markDmUnconfirmed\(entry\.site, entry\.who, entry\.opId\);/u, '等满没确认标成可能已发出');
  assert.match(src, /void watchDm\(entry, \(\) => followDmPending\(entry, \(\) => resumeOp\(qc, req, entry\.at\)\), false\);/u,
    '别的页、刷新后接着等：发起页还在提交时只等它，不自己判没送到');
  assert.match(src, /watchingDmRef\.current\.delete\(entry\.opId\);\n    if \(!mountedRef\.current\) return;/u, '离开页面只是不再显示');
  assert.match(src, /notice && \(!notice\.digest \|\| notice\.digest === shownDigest\)/u, '结果提示只在那张图下面显示');
  assert.match(src, /e\.key === DM_PENDING_KEY/u, '别的标签页发的也马上看到');
  assert.match(src, /onClick=\{\(\) => void handleSendFeishu\(false, true\)\}/u, '可能已发出时留着明确再发一次');
  assert.equal((src.match(/disabled=\{(?:!renderedPoster \|\| )?feishuLocked\}/gu) ?? []).length, 2, '页面和大图里的发到飞书都按同一把锁');
});
