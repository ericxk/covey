// 视图层防绕过统一选择器静态守卫测试：验证 11 个视图层文件全部零违规，并验证反例必被拦截
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { Linter } = require('eslint');
const tsParser = require('@typescript-eslint/parser');
const { GUARDED_VIEW_FILES, coveyViewPlugin } = require('./eslint-view-selectors.cjs');

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

function lintCode(code, filename) {
  const linter = new Linter({ configType: 'flat' });
  return linter.verify(code, [
    {
      files: ['**/*.{ts,tsx}'],
      languageOptions: {
        parser: tsParser,
        parserOptions: {
          ecmaVersion: 2022,
          sourceType: 'module',
          ecmaFeatures: { jsx: true },
        },
      },
      plugins: {
        'covey-view': coveyViewPlugin,
      },
      rules: {
        'covey-view/no-raw-view-state': 'error',
      },
    },
  ], { filename, allowInlineConfig: false });
}

test('全部 11 个受保护视图层文件通过 covey-view/no-raw-view-state 检查（零绕过）', () => {
  assert.equal(GUARDED_VIEW_FILES.length, 11);
  for (const rel of GUARDED_VIEW_FILES) {
    const abs = join(WEB_ROOT, rel);
    const code = readFileSync(abs, 'utf8');
    const msgs = lintCode(code, abs);
    assert.deepEqual(
      msgs.map((m) => `${rel}:${m.line}:${m.column} ${m.message}`),
      [],
      `${rel} 出现绕过选择器的原料状态访问`,
    );
  }
});

test('反例测试：绕过选择器直接读 .unseen / .board / .latest_status 或比对原料状态必被拦截', () => {
  const violations = [
    ['直接读 topic.unseen', 'const a = (t: any) => Boolean(t.unseen);'],
    ['直接读 topic.board', 'const a = (t: any) => t.board === "stopped";'],
    ['直接读 topic.latest_status', 'const a = (t: any) => t.latest_status === "failed";'],
    ['直接比对中文 state', 'const a = (t: any) => t.state === "在做";'],
    ['直接比对专项中文 status', 'const a = (p: any) => p.status !== "已取消";'],
    ['数组 includes 比对中文 status', 'const a = (p: any) => ["做完", "收起", "已取消"].includes(p.status);'],
    ['直接比对问题 state=open', 'const a = (q: any) => q.state === "open";'],
    ['直接比对轮次 status=stopped', 'const a = (r: any) => r.status !== "stopped";'],
    ['直接比对轮次 status=done', 'const a = (r: any) => r.status === "done";'],
    ['switch 分支比对中文 state', 'function f(t: any) { switch (t.state) { case "等你": return 1; default: return 0; } }'],
    ['从 ./lib 引入 toneOf/isRunning', 'import { toneOf, isRunning } from "./lib"; export { toneOf, isRunning };'],
    ['从 ./topicText 引入 listTone', 'import { listTone } from "./topicText"; export { listTone };'],
    ['从 ./quota 引入 capsuleOf', 'import { capsuleOf } from "./quota"; export { capsuleOf };'],
  ];

  for (const [label, snippet] of violations) {
    const msgs = lintCode(snippet, join(WEB_ROOT, 'client/src/cv/Board.tsx'));
    assert.ok(msgs.length > 0, `反例未触发拦截：${label}`);
    assert.ok(msgs.every((m) => m.ruleId === 'covey-view/no-raw-view-state'), label);
  }
});

test('正例测试：通过 topicSelectors / quotaSelectors 或读取 UI 视图态（ActionView / 设备链接）不误报', () => {
  const allowed = [
    'import { selectTopicView, openQuestionKeys } from "./topicSelectors"; export const f = (t: any) => selectTopicView(t).unreadResult;',
    'import { selectQuotaCapsule } from "./quotaSelectors"; export const f = (o: any, q: any) => selectQuotaCapsule(o, q);',
    'export const f = (v: any) => v.state === "done" || v.state !== "done";',
    'export const f = (r: any) => (r.link?.state === "ok" ? "ok" : r.link?.state === "down" ? "down" : "never");',
    'export const f = (s: any) => s.state !== "files";',
  ];

  for (const snippet of allowed) {
    const msgs = lintCode(snippet, join(WEB_ROOT, 'client/src/cv/Board.tsx'));
    assert.deepEqual(msgs, [], `合法写法被误报：${snippet}`);
  }
});
