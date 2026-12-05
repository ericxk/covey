// 网页截屏标注、长图/文档/网页分享纯逻辑与 XSS 安全防护单测。
// 跑：npm run test:share-capture
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  clampRect,
  formatShotName,
  hitHandle,
  mosaicCells,
  moveRect,
  normalizeRect,
  pointInRect,
  resizeRect,
} from '../client/src/cv/screenCapture.ts';
import {
  escapeHtml,
  isSafeShareImageUrl,
  normalizeShareInput,
  renderShareDocument,
  renderShareMarkdown,
  safeLinkHref,
} from '../shared/shareHtml.ts';
import {
  buildForwardToLeadPayload,
  collectRoundImageIds,
  defaultShareTitle,
  roundsToMarkdown,
  roundsToShareTurns,
  selectableLeadProjects,
} from '../client/src/cv/shareFormat.ts';

test('截屏几何：选区规整、裁剪、拖拽、8 方向缩放命中与马赛克网格', () => {
  assert.deepEqual(normalizeRect(100, 80, 20, 10), { x: 20, y: 10, w: 80, h: 70 });
  assert.deepEqual(clampRect({ x: -10, y: 50, w: 120, h: 90 }, 100, 100), { x: 0, y: 10, w: 100, h: 90 });
  assert.deepEqual(moveRect({ x: 10, y: 20, w: 40, h: 30 }, 80, 90, 100, 100), { x: 60, y: 70, w: 40, h: 30 });

  const box = { x: 40, y: 50, w: 100, h: 80 };
  assert.equal(hitHandle(box, 41, 51), 'nw');
  assert.equal(hitHandle(box, 140, 130), 'se');
  assert.equal(hitHandle(box, 90, 90), null);
  assert.equal(pointInRect(box, 90, 90), true);
  assert.equal(pointInRect(box, 5, 5), false);

  const shrunk = resizeRect(box, 'se', -120, -100, 200, 200);
  assert.ok(shrunk.w >= 16 && shrunk.h >= 16, '缩小时保底最小选区尺寸');

  const cells = mosaicCells({ x: 10, y: 10, w: 25, h: 25 }, 10, 100, 100);
  assert.equal(cells.length, 9);
  assert.match(formatShotName(new Date('2026-12-05T15:30:45Z')), /^截图-\d{6}\.png$/u);
});

test('网页分享渲染器：严格转义 XSS、过滤危险协议与图片、支持代码块/表格/折叠块与 nonce', () => {
  assert.equal(escapeHtml('<script>alert("x")</script>'), '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;');
  assert.equal(safeLinkHref('https://example.com/a?b=1'), 'https://example.com/a?b=1');
  assert.equal(safeLinkHref('javascript:alert(1)'), null);
  assert.equal(safeLinkHref('data:text/html,<script>'), null);
  assert.equal(isSafeShareImageUrl('data:image/png;base64,iVBORw0KGgo='), true);
  assert.equal(isSafeShareImageUrl('data:image/svg+xml;base64,PHN2Zz4='), false, '拒绝 SVG data URL 防脚本执行');
  assert.equal(isSafeShareImageUrl('https://evil.example/x.png'), false, '拒绝外链图片防追踪');

  const md = [
    '## 结论 <img src=x onerror=alert(1)>',
    '',
    '点击 [安全链接](https://example.com) 和 [危险链接](javascript:alert(1))。',
    '',
    '| 指标 | 结果 |',
    '| --- | --- |',
    '| 耗时 | 12ms |',
    '',
    '> [!WARNING] 注意事项',
    '> 不可跳过测试',
    '',
    '<details>',
    '<summary>展开日志</summary>',
    '```ts',
    'const x = "<script>";',
    '```',
    '</details>',
    '',
    '- [x] 已验证',
    '- [ ] 待部署',
  ].join('\n');

  const html = renderShareMarkdown(md);
  assert.doesNotMatch(html, /<img[^>]+onerror/iu);
  assert.doesNotMatch(html, /href="javascript:/iu);
  assert.match(html, /<a href="https:\/\/example\.com"/u);
  assert.match(html, /<table><thead><tr><th>指标<\/th><th>结果<\/th><\/tr><\/thead>/u);
  assert.match(html, /class="sh-call sh-call-warning"/u);
  assert.match(html, /<details class="sh-det"><summary>展开日志<\/summary>/u);
  assert.match(html, /&lt;script&gt;/u);
  assert.match(html, /class="sh-chk on"/u);

  const doc = renderShareDocument(
    {
      title: '测试 <script>x</script>',
      subtitle: 'T1342',
      theme: 'dark',
      turns: [
        {
          role: 'owner',
          who: '我',
          body: '看看这张图',
          images: [
            { dataUrl: 'data:image/png;base64,AAAA', alt: '合法图' },
            { dataUrl: 'data:image/svg+xml;base64,AAAA', alt: '非法图' },
          ],
        },
        { role: 'agent', who: 'Claude Code', body: md },
      ],
    },
    { scriptNonce: 'AbCdEf123456==' },
  );
  assert.match(doc, /data-theme="dark"/u);
  assert.match(doc, /<script nonce="AbCdEf123456==">/u);
  assert.match(doc, /data:image\/png;base64,AAAA/u);
  assert.doesNotMatch(doc, /image\/svg\+xml/u);
  assert.doesNotMatch(doc, /<title>.*<script>/u);
});

test('分享与转发格式化：去重图片、筛选可用负责人并构造转发正文与复用图片', () => {
  const round = {
    key: 't:2',
    seq: 2,
    who: 'Claude Code',
    owner: [
      {
        key: 't:1',
        seq: 1,
        role: 'owner',
        status: 'done',
        body: '请排查这张报错截图',
        started_at: 1764918000,
        images: [
          { id: '0123456789abcdef01234567', kind: 'sent', w: 100, h: 100 },
          { id: 'fedcba9876543210fedcba98', kind: 'sent', w: 100, h: 100, gone: true },
        ],
      },
    ],
    agent: {
      key: 't:2',
      seq: 2,
      role: 'agent',
      status: 'done',
      body: '根因已定位，见下方修复步骤。',
      ended_at: 1764918060,
      images: [
        { id: '0123456789abcdef01234567', kind: 'shown', w: 100, h: 100 },
        { id: '11223344556677889900aabb', kind: 'shown', w: 200, h: 200 },
      ],
    },
  };

  assert.deepEqual(collectRoundImageIds([round]), ['0123456789abcdef01234567', '11223344556677889900aabb']);
  const turns = roundsToShareTurns([round], new Map([['0123456789abcdef01234567', 'data:image/png;base64,AAAA']]));
  assert.equal(turns.length, 2);
  assert.equal(turns[0].images?.length, 1);

  const md = roundsToMarkdown('排查记录', 'T99', [round]);
  assert.match(md, /^# 排查记录/u);
  assert.match(md, /请排查这张报错截图/u);
  assert.match(md, /根因已定位/u);

  const fwd = buildForwardToLeadPayload([round], '请跟进修复', '排查记录', true);
  assert.match(fwd.text, /^请跟进修复\n\n【转发自网页对话：排查记录】/u);
  assert.deepEqual(fwd.reuseImages, ['0123456789abcdef01234567', '11223344556677889900aabb']);

  const fwdNoOwner = buildForwardToLeadPayload([round], '', '排查记录', false);
  assert.doesNotMatch(fwdNoOwner.text, /请排查这张报错截图/u);
  assert.deepEqual(fwdNoOwner.reuseImages, ['0123456789abcdef01234567', '11223344556677889900aabb']);

  const projects = [
    { key: 'p-cancel', title: '已取消专项', status: '已取消', lead_topic_key: 'l0', updated_at: 500 },
    { key: 'p-nolead', title: '无负责人', status: '在做', updated_at: 400 },
    { key: 'p-run', title: '前端优化', goal: '截屏工具', status: '在做', lead_topic_key: 'l1', updated_at: 200 },
    { key: 'p-wait', title: '后端网关', goal: '鉴权', status: '等你', lead_topic_key: 'l2', updated_at: 100 },
  ];
  assert.deepEqual(selectableLeadProjects(projects).map((p) => p.key), ['p-wait', 'p-run']);
  assert.deepEqual(selectableLeadProjects(projects, '截屏').map((p) => p.key), ['p-run']);
  assert.equal(defaultShareTitle('大厅', [round]), '请排查这张报错截图');
});

test('服务端分享入参校验：过滤不安全图片、支持长期有效与拒绝空列表', () => {
  const empty = normalizeShareInput({ title: '空', turns: [] });
  assert.equal(empty.ok, false);
  assert.match(empty.error, /至少选择一条对话/u);
  const ok = normalizeShareInput(
    {
      title: '  方案   讨论 ',
      expires_days: 0,
      theme: 'dark',
      turns: [
        {
          role: 'agent',
          who: 'Covey',
          body: '正文',
          images: [
            { dataUrl: 'data:image/png;base64,AAAA' },
            { dataUrl: 'javascript:alert(1)' },
          ],
        },
      ],
    },
    1_700_000_000,
  );
  assert.equal(ok.ok, true);
  assert.equal(ok.value.title, '方案 讨论');
  assert.equal(ok.value.expiresAt, null);
  assert.equal(ok.value.theme, 'dark');
  assert.equal(ok.value.turns[0].images?.length, 1);

  const timed = normalizeShareInput({ title: '7天', expires_days: 7, turns: [{ role: 'owner', who: '我', body: 'hi' }] }, 1_700_000_000);
  assert.equal(timed.ok, true);
  assert.equal(timed.value.expiresAt, 1_700_000_000 + 7 * 86400);
});
