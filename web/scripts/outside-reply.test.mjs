// 数据约定 v106：插件会话里开的直答话题在网页上接着说。服务端只把关两处：say 的 reply_external（不是布尔就拒，false 和缺省一样
// 去掉不带给 Covey），话题条目 outside 多出的 chat_type、can_reply_external（认不得的值不带，旧 Covey 没有时照旧只有名字）。
import assert from 'node:assert/strict';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

test('数据约定到 v106', async () => {
  const api = await import(resolve(root, 'shared/api.interface.ts'));
  assert.ok(api.CONTRACT_VERSION >= 106);
});

test('say 的 reply_external：不是布尔就拒，false 去掉，true 原样带给 Covey', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  const req = { topic_key: 'e'.repeat(32) };
  for (const bad of ['yes', 1, null, {}]) {
    assert.throws(() => C.checkOutbox('say', { text: '接着整理', reply_external: bad }, req), /reply_external 要是布尔/u);
  }
  const off = { text: '接着整理', reply_external: false };
  C.checkOutbox('say', off, req);
  assert.equal('reply_external' in off, false, '和旧网页发的一样：回复只留在网页');
  const on = { text: '整理好发回去', reply_external: true };
  C.checkOutbox('say', on, req);
  assert.equal(on.reply_external, true);
  const plain = { text: '接着整理' };
  C.checkOutbox('say', plain, req);
  assert.equal('reply_external' in plain, false);
});

test('话题条目的 outside：只认 group、p2p 和布尔，认不得的键不带', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.shapes.ts'));
  assert.deepEqual(S.outsideOf({ title: '项目群', chat_type: 'group', can_reply_external: true }),
    { title: '项目群', chat_type: 'group', can_reply_external: true });
  assert.deepEqual(S.outsideOf({ title: '张三', chat_type: 'p2p', can_reply_external: false }),
    { title: '张三', chat_type: 'p2p', can_reply_external: false });
  assert.deepEqual(S.outsideOf({ title: '项目群', chat_type: 'channel', can_reply_external: 'yes', extra: 1 }), { title: '项目群' });
  assert.deepEqual(S.outsideOf({ title: '项目群' }), { title: '项目群' }, '旧 Covey：只有名字');
  assert.equal(S.outsideOf('项目群'), undefined);
  assert.equal(Array.from(S.outsideOf({ title: '群'.repeat(200) }).title).length, 120);
});
