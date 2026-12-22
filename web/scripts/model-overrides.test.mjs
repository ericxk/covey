// 前端模型命名一致性（fable / 两位数次版本）与设置页「模型」区旧版覆写提示条的渲染及点击交互测试
import './plugin-auth-dom.setup.mjs';
import { after, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { formatModelName } from '../client/src/cv/modelName.ts';

const root = fileURLToPath(new URL('..', import.meta.url));
const server = await createServer({
  configFile: false,
  root,
  server: { middlewareMode: true, watch: null },
  appType: 'custom',
  logLevel: 'silent',
  resolve: {
    alias: [
      { find: '@client', replacement: path.join(root, 'client') },
      { find: '@shared', replacement: path.join(root, 'shared') },
      { find: '@', replacement: path.join(root, 'client/src') },
    ],
  },
});

beforeEach(() => {
  cleanup();
});

after(async () => {
  cleanup();
  await server.close();
  window.close();
});

const { ModelOverridesNotice } = await server.ssrLoadModule('/client/src/cv/settings/ModelOverridesNotice.tsx');

const STALE_FIXTURE = {
  status: 'stale',
  headline: '外部配置把 Claude Code 钉死在旧版',
  detail: 'Covey 不会自动修改你的外部脚本或配置文件，请按下面步骤手动解除。',
  items: [
    {
      harness: 'claude',
      tier: 'opus',
      var: 'ANTHROPIC_DEFAULT_OPUS_MODEL',
      source: 'claude_settings',
      source_label: 'Claude Code 配置文件（settings.json）',
      path: '~/.claude/settings.json',
      pinned: 'claude-opus-5-5',
      pinned_display: 'Opus 5.5',
      native: 'claude-opus-5-6',
      native_display: 'Opus 5.6',
      stale: true,
      summary: 'Opus 被锁在 Opus 5.5，CLI 原生已是 Opus 5.6',
    },
  ],
  steps: ['打开 ~/.claude/settings.json，删掉 env 里的 ANTHROPIC_DEFAULT_OPUS_MODEL 后保存。'],
};

const PINNED_FIXTURE = {
  status: 'pinned',
  headline: '检测到外部固定了 Claude Code 模型版本',
  detail: '升级 CLI 后若菜单停在旧版，可按指引解除。',
  items: [
    {
      harness: 'claude',
      tier: 'opus',
      var: 'ANTHROPIC_DEFAULT_OPUS_MODEL',
      source: 'wrapper',
      source_label: '外部启动脚本或包装环境',
      pinned: 'claude-opus-5-6',
      pinned_display: 'Opus 5.6',
      native: '',
      native_display: '',
      stale: false,
      summary: 'Opus 固定为 Opus 5.6',
    },
  ],
  steps: ['检查启动脚本里是否写死了 ANTHROPIC_DEFAULT_OPUS_MODEL。'],
};

test('formatModelName 正确处理 fable 与两位数次版本', () => {
  assert.equal(formatModelName('claude-fable-5-2'), 'Fable 5.2');
  assert.equal(formatModelName('claude-opus-5-10'), 'Opus 5.10');
  assert.equal(formatModelName('claude-opus-5-6'), 'Opus 5.6');
});

test('ModelOverridesNotice 正确渲染 stale（默认展开步骤）、pinned（默认收起步骤）与空状态', () => {
  assert.equal(renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: undefined })), '');
  assert.equal(
    renderToStaticMarkup(
      React.createElement(ModelOverridesNotice, {
        overrides: { status: 'pinned', headline: '', detail: '', items: [], steps: [] },
      }),
    ),
    '',
  );

  const staleHtml = renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: STALE_FIXTURE }));
  assert.match(staleHtml, /data-testid="model-overrides-notice"/);
  assert.match(staleHtml, /role="alert"/);
  assert.match(staleHtml, /外部配置把 Claude Code 钉死在旧版/);
  assert.match(staleHtml, /Opus 5\.5/);
  assert.match(staleHtml, /Opus 5\.6/);
  assert.match(staleHtml, /ANTHROPIC_DEFAULT_OPUS_MODEL/);
  assert.match(staleHtml, /data-testid="model-overrides-steps"/);

  const pinnedHtml = renderToStaticMarkup(React.createElement(ModelOverridesNotice, { overrides: PINNED_FIXTURE }));
  assert.match(pinnedHtml, /data-testid="model-overrides-notice"/);
  assert.match(pinnedHtml, /role="status"/);
  assert.match(pinnedHtml, /查看解除指引/);
  assert.doesNotMatch(pinnedHtml, /data-testid="model-overrides-steps"/);
});

test('ModelOverridesNotice 点击展开/收起按钮可切换解除指引并更新 aria-expanded', () => {
  const pinnedView = render(React.createElement(ModelOverridesNotice, { overrides: PINNED_FIXTURE }));
  const togglePinned = screen.getByTestId('model-overrides-toggle');
  assert.equal(togglePinned.getAttribute('aria-expanded'), 'false');
  assert.equal(screen.queryByTestId('model-overrides-steps'), null);

  fireEvent.click(togglePinned);
  assert.equal(togglePinned.getAttribute('aria-expanded'), 'true');
  assert.ok(screen.getByTestId('model-overrides-steps').textContent.includes('启动脚本'));

  fireEvent.click(togglePinned);
  assert.equal(togglePinned.getAttribute('aria-expanded'), 'false');
  assert.equal(screen.queryByTestId('model-overrides-steps'), null);
  pinnedView.unmount();

  const staleView = render(React.createElement(ModelOverridesNotice, { overrides: STALE_FIXTURE }));
  const toggleStale = screen.getByTestId('model-overrides-toggle');
  assert.equal(toggleStale.getAttribute('aria-expanded'), 'true');
  assert.ok(screen.getByTestId('model-overrides-steps').textContent.includes('settings.json'));

  fireEvent.click(toggleStale);
  assert.equal(toggleStale.getAttribute('aria-expanded'), 'false');
  assert.equal(screen.queryByTestId('model-overrides-steps'), null);
  staleView.unmount();
});
