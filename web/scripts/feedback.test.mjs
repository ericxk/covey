// 数据约定 v107（covey docs/web.md 一键反馈）：发件 feedback_submit 的校验、回执带的这条反馈、settings 条目 feedback（我的反馈）怎么理。
// 跑：npm run test:feedback
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as F from '../server/modules/workbench/workbench.feedback.ts';
import { OP_ID_RE } from '../server/modules/workbench/workbench.outbox.ts';
import {
  CONTRACT_VERSION,
  FEEDBACK_CATEGORIES,
  FEEDBACK_LIMITS,
  FEEDBACK_STATES,
  OUTBOX_KINDS,
  SETTINGS_KEYS,
  isOutboxKind,
  isSettingsKey,
} from '../shared/api.interface.ts';

const TOPIC = 'a'.repeat(32);
const UP = 'b'.repeat(32);
const png = (over) => ({ id: UP, name: '打码后.png', mime: 'image/png', size: 2048, ...over });

test('新操作和新的设置条目网页认得：发件 feedback_submit，settings 的 feedback，约定版本到 107', () => {
  assert.ok(OUTBOX_KINDS.includes('feedback_submit'));
  assert.equal(isOutboxKind('feedback_submit'), true);
  assert.ok(SETTINGS_KEYS.includes('feedback'));
  assert.equal(isSettingsKey('feedback'), true);
  assert.ok(CONTRACT_VERSION >= 107);
  assert.deepEqual([...FEEDBACK_STATES], ['received', 'investigating', 'concluded', 'merged', 'released', 'wontfix']);
  assert.deepEqual([...FEEDBACK_CATEGORIES], ['bug', 'stuck', 'slow', 'ux', 'idea', 'other']);
});

test('feedback_submit：理过的 payload 只留认得的字段，描述去掉首尾空白', () => {
  assert.deepEqual(F.feedbackSubmitShape({ category: 'bug', text: '  按钮点了没反应 ' }, '', ''), {
    payload: { category: 'bug', text: '按钮点了没反应' },
  });
  assert.deepEqual(F.feedbackSubmitShape({ category: 'stuck', text: '', job_id: 12 }, TOPIC, ''), {
    payload: { category: 'stuck', text: '', job_id: 12 },
  });
  const shaped = F.feedbackSubmitShape({ category: 'ux', text: '看图', files: [{ ...png(), extra: 1 }], masked: true }, '', '');
  assert.deepEqual(shaped, { payload: { category: 'ux', text: '看图', files: [png()], masked: true } });
});

test('feedback_submit：分类、描述、任务号、专项、话题键不对都拒，说清哪里不对', () => {
  const bad = (payload, topic = '', project = '') => F.feedbackSubmitShape(payload, topic, project).error;
  assert.match(bad({ category: 'bug', text: 'x' }, '', 'p1'), /project_key/u);
  assert.match(bad({ category: 'bug', text: 'x' }, 'k'.repeat(129)), /128/u);
  assert.match(bad({ category: 'bug', text: 'x', who: 1 }), /不认识 who/u);
  assert.match(bad({ category: 'crash', text: 'x' }), /分类只能是/u);
  assert.match(bad({ category: 'bug', text: 3 }), /文字/u);
  assert.match(bad({ category: 'bug', text: '   ' }), /写一句/u);
  assert.match(bad({ category: 'bug', text: '字'.repeat(FEEDBACK_LIMITS.text + 1) }), /最多 2000 字/u);
  assert.equal(bad({ category: 'bug', text: '字'.repeat(FEEDBACK_LIMITS.text) }), undefined);
  for (const job of [0, -1, 1.5, '3', null]) assert.match(bad({ category: 'bug', text: 'x', job_id: job }, TOPIC), /任务号/u, String(job));
  assert.match(bad({ category: 'bug', text: 'x', job_id: 3 }), /topic_key/u);
});

test('feedback_submit：截图最多 3 张 PNG、JPEG、WebP，每张不超过 10 MB，带了就要确认打过码', () => {
  const bad = (files, masked = true) => F.feedbackSubmitShape({ category: 'bug', text: 'x', files, masked }, '', '').error;
  assert.match(bad([png()], false), /打过码/u);
  assert.match(F.feedbackSubmitShape({ category: 'bug', text: 'x', files: [png()] }, '', '').error, /打过码/u);
  assert.match(bad([png(), png(), png(), png()]), /最多带 3 张/u);
  assert.match(bad([png({ mime: 'image/gif' })]), /PNG、JPEG、WebP/u);
  assert.match(bad([png({ mime: 'application/pdf' })]), /PNG、JPEG、WebP/u);
  assert.match(bad([png({ size: FEEDBACK_LIMITS.image_bytes + 1 })]), /10 MB/u);
  assert.match(bad([png({ size: 0 })]), /10 MB/u);
  assert.match(bad([png({ id: '../etc' })]), /附件 id/u);
  assert.match(bad([png({ name: '' })]), /文件名/u);
  assert.match(bad('x'), /格式不对/u);
  assert.equal(bad([png({ mime: 'image/jpeg' }), png({ id: 'c'.repeat(32), mime: 'image/webp', size: FEEDBACK_LIMITS.image_bytes })]), undefined);
  // 同一张截图交两次：Covey 会把它取两遍、落到同一个路径，在这里就拒收
  assert.match(bad([png(), png()]), /两次/u);
  assert.equal(bad([png(), png({ id: 'c'.repeat(32) })]), undefined);
  // 空数组等于没带截图：不要求 masked，也不往下带 files
  assert.deepEqual(F.feedbackSubmitShape({ category: 'bug', text: 'x', files: [] }, '', ''), { payload: { category: 'bug', text: 'x' } });
});

const ITEM = {
  id: 'F12',
  n: 12,
  state: 'investigating',
  state_words: '排查中',
  category: 'stuck',
  category_words: '停住了',
  text: '任务 #3 停住了',
  via: 'card',
  topic: { key: TOPIC, label: 'T42' },
  job_id: 3,
  images: 1,
  conclusion: '',
  links: [{ key: 'c'.repeat(32), label: 'T43' }, { label: '没有 key 的不要' }],
  handed: 'sent',
  history: [
    { state: 'received', words: '已收到', at: 1765000000, note: '' },
    { state: 'nope', words: '坏的', at: 1 },
    { state: 'investigating', words: '排查中', at: 1765000100, note: '管家开了话题 T43' },
  ],
  created_at: 1765000000,
  updated_at: 1765000100,
};

test('我的反馈：settings 条目 feedback 理成 FeedbackData，坏行丢掉，缺的上限照默认补', () => {
  const data = F.feedbackOf({ items: [ITEM, { id: 'X1', state: 'received' }, { id: 'F2', state: 'gone' }, 'x'], total: 1 });
  assert.equal(data.items.length, 1);
  assert.equal(data.total, 1);
  const [it] = data.items;
  assert.equal(it.id, 'F12');
  assert.deepEqual(it.topic, { key: TOPIC, label: 'T42' });
  assert.deepEqual(it.links, [{ key: 'c'.repeat(32), label: 'T43' }]);
  assert.deepEqual(it.history.map((h) => h.state), ['received', 'investigating']);
  assert.equal(it.history[1].note, '管家开了话题 T43');
  assert.deepEqual(data.limits, { ...FEEDBACK_LIMITS, image_mimes: [...FEEDBACK_LIMITS.image_mimes] });
  assert.deepEqual(data.categories.map((c) => c.key), [...FEEDBACK_CATEGORIES]);
  assert.equal(F.feedbackOf(null), undefined);
  assert.equal(F.feedbackOf('x'), undefined);
  assert.deepEqual(F.feedbackOf({}).items, []);
});

test('我的反馈：没有话题的反馈 topic 是 null，未知来源当网页，未知分类当其他，长字截住', () => {
  const it = F.feedbackOf({
    items: [{ ...ITEM, topic: null, via: 'fax', category: 'odd', state_words: '长'.repeat(50) }],
  }).items[0];
  assert.equal(it.topic, null);
  assert.equal(it.via, 'web');
  assert.equal(it.category, 'other');
  assert.equal(Array.from(it.state_words).length, 20);
});

test('feedback_submit 回执：data 里的 feedback 理成 FeedbackSubmitResult，形状不对是 undefined', () => {
  assert.equal(F.feedbackSubmitResultOf({ feedback: ITEM }).feedback.id, 'F12');
  assert.equal(F.feedbackSubmitResultOf({ feedback: { id: 'bad' } }), undefined);
  assert.equal(F.feedbackSubmitResultOf(null), undefined);
});

test('发件的 op_id 只收字母、数字、下划线、冒号和连字符，最多 64 个：点、斜杠、绝对路径都挡在库外', () => {
  for (const ok of ['3f1c2a9e-8b7d-4c6e-9f00-1234567890ab', 'op-1', 'hs:ok', 'a'.repeat(64)]) assert.ok(OP_ID_RE.test(ok), ok);
  for (const bad of ['', '..', '../..', '/srv/state', 'a/b', 'x.y', 'a b', 'a'.repeat(65), '反馈']) assert.ok(!OP_ID_RE.test(bad), bad);
});
