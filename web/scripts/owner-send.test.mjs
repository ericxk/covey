// 数据约定 v79（covey docs/web.md）：代发草稿完整字段整形与 owner_send_act 发件校验。
// 跑：npm run test:owner-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import {
  CONTRACT_VERSION,
  OUTBOX_KINDS,
  OWNER_SEND_ACTIONS,
  OWNER_SEND_PICKS_MAX,
  OWNER_SEND_STATES,
  OWNER_SEND_TEXT_MAX,
} from '../shared/api.interface.ts';

const DRAFT_ID = 'a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4';
const DIGEST = '0123456789ab';

test('数据约定升到 v79，发件箱认得 owner_send_act 且常量完整', () => {
  assert.ok(CONTRACT_VERSION >= 79);
  assert.ok(OUTBOX_KINDS.includes('owner_send_act'));
  assert.deepEqual([...OWNER_SEND_STATES], ['drafted', 'choose', 'unsent', 'sending', 'uncertain']);
  assert.deepEqual([...OWNER_SEND_ACTIONS], ['send', 'drop', 'pick', 'ask']);
  assert.equal(OWNER_SEND_TEXT_MAX, 4000);
  assert.equal(OWNER_SEND_PICKS_MAX, 5);
});

test('服务端整形 ownerSendOf：完整保留 v79 字段与多行正文，同时向后兼容 v34 waiting/failed/link', () => {
  const rows = S.ownerSendOf([
    {
      id: DRAFT_ID,
      to: '张三',
      state: 'drafted',
      preview: '第一行 第二行',
      created_at: 1700000001,
      updated_at: 1700000099,
      link: 'https://feishu.cn/msg/1',
      to_kind: 'p2p',
      recipient: { name: '张三', department: '基础平台', email: 'zs@example.com', open_id: 'ou_ignored' },
      why: '交付联调结果',
      text: '第一行\n第二行\n请确认【时间】',
      digest: DIGEST,
      placeholders: ['【时间】', ''],
    },
    {
      id: 'b'.repeat(32),
      to: '张敏',
      state: 'choose',
      preview: '选人',
      created_at: 1700000002,
      to_kind: 'p2p',
      candidates: [
        { index: 0, name: '张敏', department: '算法', email: 'zm1@example.com', open_id: 'ou_1' },
        { index: 1, name: '张敏', department: '产品', email: 'zm2@example.com' },
      ],
    },
    {
      id: 'c'.repeat(32),
      to: '李四',
      state: 'waiting', // v34 旧快照状态兼容
      preview: '旧版只读摘要',
      created_at: 1700000003,
      link: 'javascript:alert(1)', // 非 https 链接丢弃
      digest: 'not-a-digest', // 非法摘要丢弃
      to_kind: 'other',
    },
    {
      id: 'd'.repeat(32),
      to: '王五',
      state: 'unknown_future_state',
      preview: '未知态降级 waiting',
      created_at: 1700000004,
      reason: '网络超时',
    },
  ]);

  assert.equal(rows?.length, 4);
  assert.deepEqual(rows?.[0], {
    id: DRAFT_ID,
    to: '张三',
    state: 'drafted',
    preview: '第一行 第二行',
    created_at: 1700000001,
    link: 'https://feishu.cn/msg/1',
    to_kind: 'p2p',
    recipient: { name: '张三', department: '基础平台', email: 'zs@example.com' },
    why: '交付联调结果',
    text: '第一行\n第二行\n请确认【时间】',
    digest: DIGEST,
    placeholders: ['【时间】'],
    updated_at: 1700000099,
  });
  assert.equal(rows?.[1].state, 'choose');
  assert.deepEqual(rows?.[1].candidates, [
    { index: 0, name: '张敏', department: '算法', email: 'zm1@example.com' },
    { index: 1, name: '张敏', department: '产品', email: 'zm2@example.com' },
  ]);
  assert.equal(rows?.[2].state, 'waiting');
  assert.equal(rows?.[2].link, undefined);
  assert.equal(rows?.[2].digest, undefined);
  assert.equal(rows?.[2].to_kind, undefined);
  assert.equal(rows?.[3].state, 'waiting');
  assert.equal(rows?.[3].reason, '网络超时');
  assert.equal(S.ownerSendOf([]), undefined);
});

test('发件校验 ownerSendActShape：严格校验 4 个动作的字段、长度与话题归属', () => {
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'send', digest: DIGEST }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'send', digest: DIGEST },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '  改后正文\n第二行  ' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '改后正文\n第二行' },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'drop' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'drop' },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'pick', pick: 2 }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'pick', pick: 2 },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'ask', words: '  核对数字  ' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'ask', words: '核对数字' },
  );

  for (const [payload, topic, project] of [
    [{ draft_id: DRAFT_ID, action: 'drop' }, '', ''],
    [{ draft_id: DRAFT_ID, action: 'drop' }, 't1', 'p1'],
    [{ draft_id: 'bad-id', action: 'drop' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'resend' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'drop', extra: 1 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: 'short' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '   ' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '字'.repeat(OWNER_SEND_TEXT_MAX + 1) }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: -1 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: OWNER_SEND_PICKS_MAX }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: 1.5 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'ask', words: '  ' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'ask', words: '问'.repeat(OWNER_SEND_TEXT_MAX + 1) }, 't1', ''],
  ]) {
    assert.ok('error' in C.ownerSendActShape(payload, topic, project), JSON.stringify([payload, topic, project]));
  }
});
