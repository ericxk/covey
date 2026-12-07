// 输入栏精修、超宽单图展示、插话引擎运行中排队与 Codex 式快停撤回重改回归测试。
// 跑：npm run test:composer-recall
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import * as Q from '../client/src/cv/queuedState.ts';
import * as Co from '../client/src/cv/collab.ts';
import * as PO from '../client/src/data/pendingOps.ts';
import * as R from '../client/src/cv/recallState.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

test('必做 1：负责人页占位直白无省略号、tokens 暖石占位色、desktop-v3 清零 bar 负边距与同步富文本盒模型', () => {
  const proj = read('cv/ProjectPage.tsx');
  assert.match(proj, /placeholder="发消息给负责人"/u, '负责人页占位应为完整直白的「发消息给负责人」');
  assert.doesNotMatch(proj, /placeholder="对负责人说…"/u, '不得残留带省略号的「对负责人说…」');

  const tokens = read('cv/tokens.css');
  assert.match(tokens, /--input-placeholder:\s*#[0-9a-fA-F]{6}/u, 'tokens.css 须定义暖石输入占位色令牌');
  const placeholderDefs = tokens.match(/--input-placeholder:/gu) || [];
  assert.equal(placeholderDefs.length, 2, '深浅两套暖石主题均须定义 --input-placeholder');

  const dcss = read('cv/desktop-v3.css');
  const root = postcss.parse(dcss);
  const declsOf = (sel) => {
    const out = {};
    root.walkRules((rule) => {
      if (rule.selectors.some((s) => s.trim() === sel)) {
        rule.each((d) => {
          if (d.type === 'decl') out[d.prop] = d.value.trim();
        });
      }
    });
    return out;
  };

  const bar = declsOf('.cv:not(.m) .d-comp-dock .composer .bar');
  assert.equal(bar.margin, '0', '必须显式清零旧 composer.css 的负左右边距，避免 + 号左凸 12px');

  const ta = declsOf('.cv:not(.m) .d-comp-dock .composer textarea');
  const richBox = declsOf('.cv:not(.m) .d-comp-dock .composer .cp-richbox');
  const rich = declsOf('.cv:not(.m) .d-comp-dock .composer .cp-rich');
  assert.equal(richBox['font-size'], ta['font-size'], '富文本外盒与源码框字号一致');
  assert.equal(richBox['line-height'], ta['line-height'], '富文本外盒与源码框行高一致');
  assert.equal(richBox.padding, ta.padding, '富文本外盒与源码框内边距一致');
  assert.equal(richBox['min-height'], ta['min-height'], '富文本外盒与源码框最小单行高度一致');
  assert.equal(rich['font-size'], ta['font-size'], '富文本编辑区字号一致');
  assert.equal(rich['line-height'], ta['line-height'], '富文本编辑区行高一致');
  assert.equal(rich.padding, '0', '富文本编辑区清零旧 2px 内边距，切换源码零横向抖动');

  assert.match(dcss, /textarea::placeholder[\s\S]{0,160}var\(--input-placeholder\)/u);
  assert.match(dcss, /is-editor-empty:first-child::before[\s\S]{0,160}var\(--input-placeholder\)/u);
});

test('必做 1：单张超宽横图切入完整 contain 展示防裁白，常规横图与竖图保持原比例', () => {
  const ultraWide = R.singleSentImageSpec({ id: 'img1', w: 1600, h: 150 });
  assert.equal(ultraWide.wide, true, '1600x150（比例 > 2.4）必须识别为超宽横图');
  assert.equal(ultraWide.width, 'min(100%, 420px)');
  assert.equal(ultraWide.aspectRatio, undefined, '超宽横图不锁定 2.4 裁剪比例');

  const normalWide = R.singleSentImageSpec({ id: 'img2', w: 1200, h: 800 });
  assert.equal(normalWide.wide, false);
  assert.equal(normalWide.width, 'min(100%, 360px)');
  assert.equal(normalWide.aspectRatio, '1.5');

  const tall = R.singleSentImageSpec({ id: 'img3', w: 400, h: 900 });
  assert.equal(tall.wide, false);
  assert.equal(tall.width, 'min(100%, 200px)');
  assert.equal(tall.aspectRatio, '0.75');

  const unknownDetectedWide = R.singleSentImageSpec({ id: 'img4' }, true);
  assert.equal(unknownDetectedWide.wide, true, '缺少预设宽高但图片加载后实测超宽时自动切入完整展示');

  const imgCss = read('cv/images.css');
  assert.match(imgCss, /\.ti\.one\.wide\s*img\{[^}]*object-fit:\s*contain/u, '超宽单图必须使用 object-fit: contain');
});

test('必做 2：恢复支持插话引擎（Claude Code / Codex）运行中纯图形排队入口、⌘/Ctrl+Enter 与虚线排队气泡', () => {
  const conv = read('cv/Conversation.tsx');
  assert.doesNotMatch(conv, /const canQueueAction: boolean = false;/u, '不得硬编码关闭 canQueueAction');
  assert.match(conv, /const canQueueAction: boolean = canQueueSend && running && !stopping && !autoQueue;/u);
  assert.match(conv, /const canQueueDelivery: boolean = canQueueSend && \(running \|\| stopping \|\| queuedNow \|\| queuedJobs\.length > 0\);/u);

  const comp = read('cv/Composer.tsx');
  assert.match(comp, /const modQueue: boolean = queueSend && queueDelivery && !fresh && !onSubmit;/u, '支持插话引擎运行中须开启 ⌘/Ctrl+Enter 排队');
  assert.match(comp, /data-testid="composer-queue-btn"/u, '桌面运行中有草稿时露出纯图形排队按钮');
  assert.match(comp, /排到下一轮（\$\{QUEUE_KEY\}）/u, '纯图形排队钮 hover 标明排到下一轮快捷键');
});

test('必做 3A：stopping 状态发送自动转 delivery=queue 且剥离旧 target_job_id', () => {
  // 支持插话引擎刚点停止（stopping=true）：直接回车（requested='steer'）也必须转 queue，避免命中旧 target_job_id 报红字
  assert.equal(
    Q.resolveSayDelivery({
      requested: 'steer',
      autoQueue: false,
      stopping: true,
      queueSend: true,
      queueDelivery: true,
      fresh: false,
      hasCustomSubmit: false,
    }),
    'queue',
  );
  // 哪怕 queueDelivery 瞬时未刷新，只要 stopping && queueSend 也转 queue
  assert.equal(
    Q.resolveSayDelivery({
      requested: undefined,
      autoQueue: false,
      stopping: true,
      queueSend: true,
      queueDelivery: false,
      fresh: false,
      hasCustomSubmit: false,
    }),
    'queue',
  );
  // 新话题和答题不受影响
  assert.equal(
    Q.resolveSayDelivery({
      requested: 'steer',
      autoQueue: false,
      stopping: true,
      queueSend: true,
      queueDelivery: true,
      fresh: true,
      hasCustomSubmit: false,
    }),
    undefined,
  );
  assert.equal(
    Q.resolveSayDelivery({
      requested: 'steer',
      autoQueue: false,
      stopping: true,
      queueSend: true,
      queueDelivery: true,
      fresh: false,
      hasCustomSubmit: true,
    }),
    undefined,
  );

  // sayPayload 透传 reuse_images，且 delivery='queue' 时强制清空 target_job_id
  const input = { where: 'topic', here: 't1', picks: [], integrator: null, quote: null, snap: undefined, butler: null, collabs: [] };
  const plan = { route: null, topicKey: 't1', owner: '', helpers: [], collab: '', line: '', change: false, choices: [], blocked: '', integrator: null, title: '', chip: '' };
  const qPayload = Co.sayPayload('重发这段', [], input, plan, 'queue', '12871', ['0123456789abcdef0123456789abcdef']);
  assert.equal(qPayload.delivery, 'queue');
  assert.equal(qPayload.target_job_id, undefined);
  assert.deepEqual(qPayload.reuse_images, ['0123456789abcdef0123456789abcdef']);

  // pendingOps 完整保留 PendingFile.id/size 与 reuseImages
  const intent = PO.buildIntentFromOutbox(
    {
      op_id: 'op-r1',
      kind: 'say',
      topic_key: 't1',
      payload: {
        text: '带图重发',
        reuse_images: ['0123456789abcdef0123456789abcdef'],
      },
    },
    { files: [{ id: 'a'.repeat(32), name: 'shot.png', mime: 'image/png', size: 2048 }] },
  );
  assert.equal(intent.type, 'say');
  assert.deepEqual(intent.reuseImages, ['0123456789abcdef0123456789abcdef']);
  assert.equal(intent.files?.[0].id, 'a'.repeat(32));
  assert.equal(intent.files?.[0].size, 2048);
});

test('必做 3B/3C：双击 Esc 焦点门控、停并重改提取文字与图片、空框 ↑ 优先级回拉', () => {
  // 1. 双击 Esc：650ms 内第二次按触发，超时重新计时，非聚焦/有弹层/组字态严格拦截
  const blocked = R.advanceDoubleEsc(1000, 1200, { paneFocused: false, active: true, blocked: false });
  assert.deepEqual(blocked, { action: 'ignore', nextLastAt: 0 });
  const overlay = R.advanceDoubleEsc(1000, 1200, { paneFocused: true, active: true, blocked: true });
  assert.deepEqual(overlay, { action: 'ignore', nextLastAt: 0 });
  const first = R.advanceDoubleEsc(0, 1000, { paneFocused: true, active: true, blocked: false });
  assert.deepEqual(first, { action: 'arm', nextLastAt: 1000 });
  const trigger = R.advanceDoubleEsc(1000, 1400, { paneFocused: true, active: true, blocked: false });
  assert.deepEqual(trigger, { action: 'trigger', nextLastAt: 0 });
  const expired = R.advanceDoubleEsc(1000, 1000 + R.ESC_DOUBLE_WINDOW_MS + 50, { paneFocused: true, active: true, blocked: false });
  assert.deepEqual(expired, { action: 'arm', nextLastAt: 1000 + R.ESC_DOUBLE_WINDOW_MS + 50 });

  // 2. extractRecallFromRound：去掉“附件：图片 N 张”，保留未过期 sent 图片，排除 shown/gone
  const turns = [
    {
      key: 'lead1:1',
      seq: 1,
      role: 'owner',
      status: 'done',
      topic_key: 'lead1',
      body: '这个和负责人说 貌似字只能漏了一部分\n附件：图片 1 张',
      images: [
        { id: '0123456789abcdef0123456789abcdef', kind: 'sent', w: 1600, h: 150 },
        { id: 'fedcba9876543210fedcba9876543210', kind: 'sent', gone: true },
        { id: '11111111111111111111111111111111', kind: 'shown' },
      ],
    },
    {
      key: 'lead1:2',
      seq: 2,
      role: 'agent',
      status: 'running',
      job_id: '12871',
      topic_key: 'lead1',
      body: '正在查看',
    },
  ];
  const recalled = R.extractRecallFromRound(turns, 'lead1', '12871');
  assert.ok(recalled);
  assert.equal(recalled.text, '这个和负责人说 貌似字只能漏了一部分');
  assert.deepEqual(recalled.reuseImages, ['0123456789abcdef0123456789abcdef']);

  // 3. 空框 ↑ 回拉优先级：失败气泡 > 最新排队消息 > 刚手动停掉轮次
  const failedPending = { id: 'op-f', text: '是指只漏了一部分', at: 200, baseSeq: 2, phase: 'failed', error: '已结束' };
  const queuedJob = { job_id: '12900', message_id: 'web-q1', text: '下一轮顺便查日志', created_at: 210 };
  const stoppedTurns = [
    { key: 't1:1', seq: 1, role: 'owner', status: 'done', topic_key: 't1', body: '刚被我停掉的话', images: [{ id: 'aaaa1111bbbb2222cccc3333dddd4444', kind: 'sent' }] },
    { key: 't1:2', seq: 2, role: 'agent', status: 'stopped', job_id: '12871', topic_key: 't1', body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。' },
  ];

  // 非空/非聚焦/有 @ 候选/有弹层一律不触发
  assert.equal(
    R.pickUpArrowRecall({ draft: '有字', paneFocused: true, blocked: false, pending: [failedPending], outbox: [], queuedJobs: [queuedJob], turns: stoppedTurns, topicKey: 't1' }),
    null,
  );
  assert.equal(
    R.pickUpArrowRecall({ draft: '', paneFocused: false, blocked: false, pending: [failedPending], outbox: [], queuedJobs: [queuedJob], turns: stoppedTurns, topicKey: 't1' }),
    null,
  );
  assert.equal(
    R.pickUpArrowRecall({ draft: '', paneFocused: true, blocked: true, pending: [failedPending], outbox: [], queuedJobs: [queuedJob], turns: stoppedTurns, topicKey: 't1' }),
    null,
  );

  // 优先级 1：失败气泡
  const hitFail = R.pickUpArrowRecall({
    draft: '', paneFocused: true, blocked: false, pending: [failedPending], outbox: [], queuedJobs: [queuedJob], turns: stoppedTurns, topicKey: 't1',
  });
  assert.equal(hitFail?.source, 'failed');
  assert.equal(hitFail?.text, '是指只漏了一部分');

  // 优先级 2：排队中消息
  const hitQueue = R.pickUpArrowRecall({
    draft: '', paneFocused: true, blocked: false, pending: [], outbox: [], queuedJobs: [queuedJob], turns: stoppedTurns, topicKey: 't1',
  });
  assert.equal(hitQueue?.source, 'queued');
  assert.equal(hitQueue?.jobId, '12900');
  assert.equal(hitQueue?.text, '下一轮顺便查日志');

  // 优先级 3：刚手动停掉轮次（附带图片 reuseImages）
  const hitStopped = R.pickUpArrowRecall({
    draft: '', paneFocused: true, blocked: false, pending: [], outbox: [], queuedJobs: [], turns: stoppedTurns, topicKey: 't1',
  });
  assert.equal(hitStopped?.source, 'stopped');
  assert.equal(hitStopped?.text, '刚被我停掉的话');
  assert.deepEqual(hitStopped?.reuseImages, ['aaaa1111bbbb2222cccc3333dddd4444']);
});

test('必做 3D：已停止空轮次瘦身单行精准识别三类模板句，不误隐真实正文或告警', () => {
  const base = { key: 't:2', seq: 2, role: 'agent', status: 'stopped', job_id: '12871', started_at: 100, ended_at: 134, artifacts: [] };
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在这张卡或专项卡里。' }), true);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。' }), true);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在私聊里。' }), true);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。你撤回了这条消息，任务随之停下。已保存的结果和记录保留在本话题。' }), true);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '没开工，已取消' }), true);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '' }), true);

  // 非 stopped 状态、有真实回答正文、有远端/后台命令警告、有产物/图片时不隐藏
  assert.equal(R.isStoppedTemplateTurn({ ...base, status: 'done', body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。' }), false);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '我已经改完前两步，第三步还没来得及跑。' }), false);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。\n\n后台长命令 bg-123456 仍在运行。' }), false);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。', artifacts: [{ name: 'out.md' }] }), false);
  assert.equal(R.isStoppedTemplateTurn({ ...base, body: '任务 #12871 已停止。已保存的结果和记录保留在本话题。', images: [{ id: 'a'.repeat(32), kind: 'shown' }] }), false);

  // 组件接线检查：失败气泡一键恢复钮 + 已停止单行瘦身 + 停并重改
  const bits = read('cv/ConvBits.tsx');
  assert.match(bits, /按新一轮发送/u);
  assert.match(bits, /放回输入框/u);
  const ct = read('cv/chatTurn.tsx');
  assert.match(ct, /isStoppedTemplateTurn/u);
  assert.match(ct, /编辑重发/u);
  assert.match(ct, /stopped-slim-turn/u);
});
