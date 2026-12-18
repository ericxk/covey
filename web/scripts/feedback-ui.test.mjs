// 一键反馈 v1 前端纯逻辑、发件追踪、上传/提交/轮询编排、设置导航与样式规则单测
// 跑：npm run test:feedback-ui
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as FB from '../client/src/cv/feedback.ts';
import * as FDS from '../client/src/cv/feedbackDialogState.ts';
import * as OT from '../client/src/cv/opTrack.ts';
import * as OW from '../client/src/cv/opWords.ts';
import * as SN from '../client/src/cv/settingsNav.ts';
import * as SS from '../client/src/cv/settingsSearch.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');

const TOPIC = 'a'.repeat(32);
const UP_ID = 'b'.repeat(32);

const makeItem = (over = {}) => ({
  id: 'F12',
  n: 12,
  state: 'received',
  state_words: '已收到',
  category: 'stuck',
  category_words: '停住了',
  text: '点了检查并继续还是停住',
  via: 'web',
  topic: { key: TOPIC, label: 'T2718' },
  job_id: 12,
  images: 1,
  conclusion: '',
  links: [],
  handed: 'sent',
  history: [{ state: 'received', words: '已收到', at: 1734500000, note: '' }],
  created_at: 1734500000,
  updated_at: 1734500000,
  ...over,
});

test('表单与截图校验：无话题必填描述、带话题可空、超 2000 字拦、带图必须勾选已打码', () => {
  assert.match(
    FB.validateFeedbackForm({ category: 'bug', text: '   ', topicKey: '', imageCount: 0, masked: false }),
    /未关联话题/,
  );
  assert.equal(
    FB.validateFeedbackForm({ category: 'stuck', text: '', topicKey: TOPIC, jobId: 7, imageCount: 0, masked: false }),
    '',
  );
  // 按码点计数：2000 个表情允许，2001 个拒绝
  assert.equal(
    FB.validateFeedbackForm({ category: 'idea', text: '😀'.repeat(2000), topicKey: '', imageCount: 0, masked: false }),
    '',
  );
  assert.match(
    FB.validateFeedbackForm({ category: 'idea', text: '😀'.repeat(2001), topicKey: '', imageCount: 0, masked: false }),
    /最多 2000 字/,
  );
  assert.match(
    FB.validateFeedbackForm({ category: 'bug', text: '看图', topicKey: '', imageCount: 1, masked: false }),
    /涂掉密钥/,
  );
  assert.equal(
    FB.validateFeedbackForm({ category: 'bug', text: '看图', topicKey: '', imageCount: 1, masked: true }),
    '',
  );

  assert.equal(FB.validateFeedbackFile({ name: 'a.png', type: 'image/png', size: 1024 }, 0), '');
  assert.equal(FB.validateFeedbackFile({ name: 'a.webp', type: 'image/webp', size: 1024 }, 2), '');
  assert.match(FB.validateFeedbackFile({ name: 'a.png', type: 'image/png', size: 1024 }, 3), /最多带 3 张/);
  assert.match(FB.validateFeedbackFile({ name: 'a.gif', type: 'image/gif', size: 1024 }, 0), /PNG、JPEG 或 WebP/);
  assert.match(FB.validateFeedbackFile({ name: 'big.jpg', type: 'image/jpeg', size: 10 * 1024 * 1024 + 1 }, 0), /不能超过 10 MB/);
});

test('parsePositiveJobId 与 buildFeedbackOutboxRequest：严格守住 v107 契约字段', () => {
  assert.equal(FB.parsePositiveJobId('12'), 12);
  assert.equal(FB.parsePositiveJobId(88), 88);
  assert.equal(FB.parsePositiveJobId('0'), undefined);
  assert.equal(FB.parsePositiveJobId('-3'), undefined);
  assert.equal(FB.parsePositiveJobId('abc'), undefined);
  assert.equal(FB.parsePositiveJobId(null), undefined);

  // 无话题时不带 topic_key、job_id、project_key、masked
  const plain = FB.buildFeedbackOutboxRequest(
    'fb-1',
    { category: 'ux', text: '  按钮略挤  ', topicKey: '', jobId: 9, masked: false },
    [],
  );
  assert.deepEqual(plain, {
    op_id: 'fb-1',
    kind: 'feedback_submit',
    payload: { category: 'ux', text: '按钮略挤' },
  });
  assert.equal('project_key' in plain, false);
  assert.equal('topic_key' in plain, false);

  // 带话题、失败轮次与已打码截图
  const withShot = FB.buildFeedbackOutboxRequest(
    'fb-2',
    { category: 'stuck', text: '', topicKey: TOPIC, jobId: 12, masked: true },
    [{ id: UP_ID, name: '打码.png', mime: 'image/png', size: 4096 }],
  );
  assert.deepEqual(withShot, {
    op_id: 'fb-2',
    kind: 'feedback_submit',
    topic_key: TOPIC,
    payload: {
      category: 'stuck',
      text: '',
      job_id: 12,
      files: [{ id: UP_ID, name: '打码.png', mime: 'image/png', size: 4096 }],
      masked: true,
    },
  });

  // 未勾选 masked 时不硬编码 masked: true
  const unmaskedShot = FB.buildFeedbackOutboxRequest(
    'fb-3',
    { category: 'bug', text: '测试', topicKey: '', masked: false },
    [{ id: UP_ID, name: '原图.png', mime: 'image/png', size: 1024 }],
  );
  assert.equal('masked' in unmaskedShot.payload, false);
});

test('classifyFeedbackError：旧服务端 400 kind 不合法给出温和升级提示，其余 400 原样保留中文原因', () => {
  const oldSrv = FB.classifyFeedbackError({ response: { status: 400, data: { message: 'kind 不合法' } } });
  assert.equal(oldSrv.unsupported, true);
  assert.match(oldSrv.message, /升级网页服务/);

  const badMask = FB.classifyFeedbackError({
    response: { status: 400, data: { message: '截图要先在标注里把密钥、账号这类信息涂掉，确认打过码再交' } },
  });
  assert.equal(badMask.unsupported, false);
  assert.match(badMask.message, /确认打过码/);

  const dup = FB.classifyFeedbackError({ response: { status: 409, data: { message: '' } } });
  assert.equal(dup.unsupported, false);
  assert.match(dup.message, /已经提交过/);
});

test('uploadFeedbackFile：经 /api/uploads 分段上传，支持瞬时错误重试并返回 SayFile', async () => {
  const data = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10, 1, 2, 3, 4]);
  const fakeFile = new File([data], 'shot.png', { type: 'image/png' });

  const calls = [];
  let part0Tries = 0;
  const api = {
    uploadStart: async (body) => {
      calls.push(['start', body]);
      return { id: UP_ID, parts: 2, part_bytes: 8 };
    },
    uploadPart: async (id, body) => {
      calls.push(['part', id, body.n, body.data.length]);
      if (body.n === 0 && part0Tries === 0) {
        part0Tries += 1;
        throw Object.assign(new Error('503'), { response: { status: 503 } });
      }
    },
    uploadDone: async (id) => {
      calls.push(['done', id]);
      return { id, name: 'shot.png', mime: 'image/png', size: data.length };
    },
  };

  const out = await FB.uploadFeedbackFile(fakeFile, api);
  assert.deepEqual(out, { id: UP_ID, name: 'shot.png', mime: 'image/png', size: data.length });
  assert.equal(calls.filter((c) => c[0] === 'part' && c[2] === 0).length, 2);
  assert.equal(calls.filter((c) => c[0] === 'part' && c[2] === 1).length, 1);
  assert.equal(calls[calls.length - 1][0], 'done');
});

test('submitFeedbackOp：支持 POST ?wait=8 转 GET 轮询回执、提取 data.feedback、failed 原样回显与旧端 400 降级', async () => {
  const item = makeItem({ id: 'F3', n: 3 });
  const req = FB.buildFeedbackOutboxRequest('fb-poll', { category: 'stuck', text: '', topicKey: TOPIC, jobId: 12, masked: false }, []);

  // 1) POST 返回 new，第 2 次轮询 done 并带一次性 data.feedback
  let pollN = 0;
  let postWait = 0;
  let pollWait = 0;
  const ok = await FB.submitFeedbackOp(
    {
      postOutbox: async (_body, wait) => {
        postWait = wait;
        return { seq: 1, op_id: 'fb-poll', state: 'new', message: '' };
      },
      fetchOutboxStatus: async (opId, wait) => {
        pollN += 1;
        pollWait = wait;
        if (pollN === 1) return { op_id: opId, kind: 'feedback_submit', state: 'new', message: '' };
        return {
          op_id: opId,
          kind: 'feedback_submit',
          state: 'done',
          message: '📮 已记下反馈 F3，转给管家安排只读排查；有进展会私聊告诉你。',
          data: { feedback: item },
        };
      },
    },
    req,
    { timeoutMs: 5000, waitSec: 8 },
  );
  assert.equal(postWait, 8);
  assert.ok(pollWait >= 1 && pollWait <= 8);
  assert.equal(ok.phase, 'done');
  assert.equal(ok.item?.id, 'F3');
  assert.equal(ok.message.startsWith('已记下反馈 F3'), true);

  // 2) Covey 回 failed 原样显示 message
  const fail = await FB.submitFeedbackOp(
    {
      postOutbox: async () => ({ seq: 2, op_id: 'fb-fail', state: 'new', message: '' }),
      fetchOutboxStatus: async (opId) => ({
        op_id: opId,
        kind: 'feedback_submit',
        state: 'failed',
        message: '这个话题里没有任务 #999',
      }),
    },
    req,
    { timeoutMs: 2000 },
  );
  assert.equal(fail.phase, 'failed');
  assert.equal(fail.message, '这个话题里没有任务 #999');

  // 3) 旧服务端 400 kind 不合法 → unsupported
  const unsup = await FB.submitFeedbackOp(
    {
      postOutbox: async () => {
        throw { response: { status: 400, data: { message: 'kind 不合法' } } };
      },
      fetchOutboxStatus: async () => {
        throw new Error('should not poll');
      },
    },
    req,
  );
  assert.equal(unsup.phase, 'unsupported');
  assert.match(unsup.message, /升级网页服务/);

  // 4) 同 op_id 重试遇 409（上次 POST 已落库但响应丢失或超时）：直接转 GET 续查回执并拿回 done + data.feedback，不重复建单
  const dupItem = makeItem({ id: 'F4', n: 4 });
  const polledIds = [];
  const dupRecovered = await FB.submitFeedbackOp(
    {
      postOutbox: async () => {
        throw { response: { status: 409, data: { message: '这个操作已经发过了' } } };
      },
      fetchOutboxStatus: async (opId, wait) => {
        polledIds.push([opId, wait]);
        return {
          op_id: opId,
          kind: 'feedback_submit',
          state: 'done',
          message: '📮 已记下反馈 F4，转给管家安排只读排查；有进展会私聊告诉你。',
          data: { feedback: dupItem },
        };
      },
    },
    req,
    { timeoutMs: 3000, waitSec: 8 },
  );
  assert.equal(dupRecovered.phase, 'done');
  assert.equal(dupRecovered.opId, 'fb-poll');
  assert.equal(dupRecovered.item?.id, 'F4');
  assert.equal(polledIds.length, 1);
  assert.equal(polledIds[0][0], 'fb-poll');

  // 5) 409 后 GET 返回 404 时立即退回提示，不空转等到超时
  const dupGone = await FB.submitFeedbackOp(
    {
      postOutbox: async () => {
        throw { response: { status: 409, data: { message: '这个操作已经发过了' } } };
      },
      fetchOutboxStatus: async () => {
        throw { response: { status: 404 } };
      },
    },
    req,
    { timeoutMs: 3000, waitSec: 8 },
  );
  assert.equal(dupGone.phase, 'unsent');
  assert.match(dupGone.message, /已经发过了|已经提交过/);
});

test('feedbackDialogState：提交中锁定切页签与关闭，结束后恢复可切换与关闭', () => {
  FDS.setFeedbackDialogBusy(false);
  FDS.closeFeedbackDialog();

  FDS.openFeedbackDialog({ tab: 'submit', topicKey: TOPIC, category: 'bug', explicitContext: true });
  const seq1 = FDS.getFeedbackDialogState().seq;
  assert.equal(FDS.getFeedbackDialogState().open, true);
  assert.equal(FDS.getFeedbackDialogState().tab, 'submit');

  // 非提交态允许来回切页签
  FDS.setFeedbackDialogTab('list');
  assert.equal(FDS.getFeedbackDialogState().tab, 'list');
  FDS.setFeedbackDialogTab('submit');
  assert.equal(FDS.getFeedbackDialogState().tab, 'submit');

  // 进入提交态：切页签、关闭与重开均被拦住
  FDS.setFeedbackDialogBusy(true);
  FDS.setFeedbackDialogTab('list');
  assert.equal(FDS.getFeedbackDialogState().tab, 'submit');
  FDS.closeFeedbackDialog();
  assert.equal(FDS.getFeedbackDialogState().open, true);
  FDS.openFeedbackDialog({ tab: 'list' });
  assert.equal(FDS.getFeedbackDialogState().seq, seq1);
  assert.equal(FDS.getFeedbackDialogState().tab, 'submit');

  // 提交结束解锁后可正常切页签与关闭
  FDS.setFeedbackDialogBusy(false);
  FDS.setFeedbackDialogTab('list');
  assert.equal(FDS.getFeedbackDialogState().tab, 'list');
  FDS.closeFeedbackDialog();
  assert.equal(FDS.getFeedbackDialogState().open, false);
});

test('mergeFeedbackItem、列表可见性与筛选：插到顶部并去重，404 隐藏入口，null 画空态', () => {
  assert.equal(FB.feedbackListVisible(['feedback_submit'], { supported: false }), false);
  assert.equal(FB.feedbackListVisible(['feedback_submit'], { supported: true, response: null }), true);
  assert.equal(FB.feedbackListVisible(['say'], { supported: true, response: null }), false);

  const f1 = makeItem({ id: 'F1', n: 1, state: 'released', state_words: '已上线' });
  const f2 = makeItem({ id: 'F2', n: 2, state: 'investigating', state_words: '排查中' });

  // 从 null 响应首次插入
  const r1 = FB.mergeFeedbackItem({ supported: true, response: null }, f1);
  assert.equal(r1.supported, true);
  assert.deepEqual(r1.response?.data.items.map((x) => x.id), ['F1']);
  assert.equal(r1.response?.data.total, 1);

  // 插第二条到顶部
  const r2 = FB.mergeFeedbackItem(r1, f2);
  assert.deepEqual(r2.response?.data.items.map((x) => x.id), ['F2', 'F1']);
  assert.equal(r2.response?.data.total, 2);

  // 重复 id 去重且不重复累加 total
  const r3 = FB.mergeFeedbackItem(r2, { ...f1, conclusion: '已修复并上线' });
  assert.deepEqual(r3.response?.data.items.map((x) => x.id), ['F1', 'F2']);
  assert.equal(r3.response?.data.items[0].conclusion, '已修复并上线');
  assert.equal(r3.response?.data.total, 2);

  assert.deepEqual(FB.filterFeedbackItems(r3.response.data.items, 'open').map((x) => x.id), ['F2']);
  assert.deepEqual(FB.filterFeedbackItems(r3.response.data.items, 'done').map((x) => x.id), ['F1']);
  assert.equal(FB.feedbackStateTone('investigating'), 'active');
  assert.equal(FB.feedbackStateTone('released'), 'ok');
  assert.equal(FB.feedbackStateTone('wontfix'), 'muted');
});

test('opTrack / opWords / settingsNav / settingsSearch 联动：识别 feedback_submit 与我的反馈导航', () => {
  const plan = OT.pullPlan({ kind: 'feedback_submit', topic_key: TOPIC, payload: { category: 'stuck', text: '' } });
  assert.deepEqual(plan, { all: [{ t: 'feedback' }], follow: [{ t: 'feedback' }] });

  const patched = OT.patchedPulls([{ type: 'settings', key: 'feedback' }]);
  assert.deepEqual(patched, [{ t: 'feedback' }]);

  const line = OW.opLine({ kind: 'feedback_submit', payload: {}, state: 'done', message: '已记下反馈 F3' });
  assert.equal(line, '已记下反馈 F3');

  const tabs = SN.composeSettingsTabs({
    baseTabs: [{ key: 'config', label: '模型' }],
    feedbackTab: FB.FEEDBACK_TAB,
    upgradeTab: { key: 'upgrade', label: '更新' },
  });
  const groups = SN.groupSettingsTabs(tabs);
  const sys = groups.find((g) => g.key === 'system');
  assert.ok(sys?.tabs.some((t) => t.key === 'feedback' && t.label === '我的反馈'));

  const found = SS.filterGroups(SS.searchGroups({ tabs: [], feishu: '' }, tabs), '反馈');
  assert.ok(found.some((g) => g.tab === 'feedback'));
});

test('静态门禁守卫：feedback.css 全入 @layer、零裸色值、零 vh，且接入失败轮与排除话题回执气泡', () => {
  const css = readCv('feedback.css');
  assert.match(css, /@layer ui\s*\{/u);
  assert.match(css, /@layer phone\s*\{/u);
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/iu, 'feedback.css 禁止裸 hex 色值');
  assert.doesNotMatch(css, /\b\d+(?:\.\d+)?vh\b/iu, 'feedback.css 禁止裸 vh');

  const timeline = readCv('Timeline.tsx');
  assert.match(timeline, /<span>反馈问题<\/span>/u);
  assert.doesNotMatch(timeline, /反馈这个问题/u);
  assert.match(timeline, /data-close-sheet="1"/u);
  assert.match(timeline, /category:\s*'stuck'/u);

  const board = readCv('Board.tsx');
  assert.match(board, /<span>反馈问题<\/span>/u);
  assert.doesNotMatch(board, /反馈这个问题/u);
  assert.match(board, /data-close-sheet="1"/u);

  const recover = readCv('RecoverBits.tsx');
  assert.match(recover, /\[data-close-sheet="1"\]/u);

  const dialog = readCv('FeedbackDialog.tsx');
  assert.match(dialog, /hidden=\{activeTab !== 'submit'\}/u, '切去我的反馈时表单须常驻挂载不丢草稿');
  assert.match(dialog, /disablePointerDismissal=\{submitting\}/u, '桌面端提交中须禁止点遮罩关闭');
  assert.match(dialog, /dismissible=\{!submitting\}/u, '手机端提交中须禁止下滑/遮罩/Esc 关闭');
  assert.match(dialog, /details\.cancel\(\)/u, '桌面端提交中须拦截 Esc 关闭');

  const form = readCv('FeedbackForm.tsx');
  assert.match(form, /draftOpIdRef/u, '同草稿超时或断网重试须复用 op_id');

  const list = readCv('FeedbackList.tsx');
  assert.match(list, /if\s*\(q\.isError\s*&&\s*!q\.data\)/u, '已有数据时刷新失败不可整页换成报错态');
  assert.match(list, /data-testid="feedback-list-refresh-error"/u);

  const conv = readCv('Conversation.tsx');
  assert.match(conv, /o\.kind\s*!==\s*'feedback_submit'/u);

  const annotator = readCv('ImageAnnotator.tsx');
  assert.match(annotator, /initialTool\?: AnnotateTool/u);
  assert.match(annotator, /maxBytes\?: number/u);
});
