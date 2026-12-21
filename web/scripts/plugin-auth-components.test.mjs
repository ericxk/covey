// 插件账号轨道与登录弹窗的真实 React 交互测试。
// 跑：npm run test:plugins；JSDOM 不读浏览器，也不会发起真实登录。
import { after, beforeEach, test } from 'node:test';
import './plugin-auth-dom.setup.mjs';
import assert from 'node:assert/strict';
import React, { act } from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { loadPluginComponents } from './plugin-auth-components.setup.mjs';

const track = (id, label, state, extra = {}) => ({ track_id: id, label, state, can_login: true, can_logout: true, ...extra });
const detail = (tracks, authSteps = ['qr', 'scanned', 'waiting', 'external_verify']) => ({
  v: 81, id: 'demo', name: '示例插件', summary: '', enabled: true, can_toggle: false, status: 'running',
  auth_title: '账号', auth_tracks: tracks, auth_steps: authSteps, config_values: {}, secrets: [],
  meta: { version: '1.0.0', publisher: '测试', source: 'private', runtime_kind: 'builtin', capabilities: [], permissions: [] },
  updates: {}, danger: { can_uninstall: false }, rev: 'r1',
});
const wrapper = ({ children }) => (
  React.createElement(QueryClientProvider, { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }, React.createElement(MemoryRouter, null, children))
);

const { PluginDetail, PluginAuthDialog, close } = await loadPluginComponents();

beforeEach(() => {
  cleanup();
  globalThis.__pluginAuthTest = {
    detail: { data: null, isLoading: false, refetch: async () => {} },
    sent: [],
    cleared: [],
    sendOp: async (op) => {
      globalThis.__pluginAuthTest.sent.push(op.payload);
      return { phase: 'done', data: { ok: true } };
    },
    clearImChatCache: async (arg) => { globalThis.__pluginAuthTest.cleared.push(arg); },
    opSeq: 0,
  };
});
after(async () => { cleanup(); await close(); window.close(); });

test('多轨详情页逐行显示各自账号和状态，登录只发当前轨，分域退出带 track_id 且防连点', async () => {
  let refetches = 0;
  const sent = [];
  const resolveOps = [];
  globalThis.__pluginAuthTest.detail = {
    data: { data: detail([track('feishu', '飞书账号', 'signed_in', { account: '飞书示例' }), track('sso', '公司 SSO', 'signed_out')]) },
    isLoading: false, refetch: async () => { refetches += 1; },
  };
  globalThis.__pluginAuthTest.sendOp = (op) => {
    if (op.payload.action === 'auth_cancel') {
      sent.push(op.payload);
      return Promise.resolve({ phase: 'done', data: { ok: true } });
    }
    return new Promise((resolve) => {
      sent.push(op.payload);
      resolveOps.push(resolve);
    });
  };
  const view = render(React.createElement(PluginDetail, { pluginId: "demo", offline: false }), { wrapper });

  const feishu = screen.getByTestId('plugin-auth-track-feishu');
  const sso = screen.getByTestId('plugin-auth-track-sso');
  assert.equal(within(feishu).getByText('飞书示例').textContent, '飞书示例');
  assert.equal(within(sso).getByText('未登录').textContent, '未登录');
  assert.equal(screen.queryByTestId('plugin-account-state'), null);

  fireEvent.click(within(sso).getByRole('button', { name: '登录' }));
  await waitFor(() => assert.equal(screen.getByTestId('auth-subtitle').textContent, '账号 2/2 · 公司 SSO'));
  assert.equal(sent.filter((p) => p.action === 'auth_start')[0].track_id, 'sso');
  await act(async () => { resolveOps[0]({ phase: 'done', data: { session_id: 's', kind: 'qr', status: 'pending', qr: { size: 3, rows: ['110', '010', '101'] } } }); });
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  await waitFor(() => assert.equal(screen.queryByTestId('plugin-auth-dialog'), null));

  fireEvent.click(within(feishu).getByRole('button', { name: '退出' }));
  const logouts = () => sent.filter((p) => p.action === 'auth_logout');
  assert.equal(logouts().length, 1);
  assert.deepEqual(logouts()[0], { action: 'auth_logout', plugin_id: 'demo', track_id: 'feishu' });
  const busy = within(feishu).getByRole('button', { name: '退出中…' });
  fireEvent.click(busy);
  assert.equal(busy.disabled, true);
  assert.equal(logouts().length, 1);
  await act(async () => { resolveOps.at(-1)({ phase: 'done', data: { ok: true } }); await Promise.resolve(); });
  assert.equal(refetches, 1);
  assert.equal(globalThis.__pluginAuthTest.cleared.length, 0, '分域退出不清整个插件的聊天缓存');
  view.unmount();
});

test('单轨详情仍是一行，未登录不显示退出；单轨退出保持原接口并清插件聊天缓存', async () => {
  const sent = [];
  globalThis.__pluginAuthTest.sendOp = (op) => {
    sent.push(op.payload);
    return Promise.resolve({ phase: 'done', data: { ok: true } });
  };
  globalThis.__pluginAuthTest.detail = {
    data: { data: detail([track('only', '账号登录', 'signed_in', { account: '唯一账号' })]) },
    isLoading: false, refetch: async () => {},
  };
  const view = render(React.createElement(PluginDetail, { pluginId: "demo", offline: false }), { wrapper });
  assert.ok(screen.getByTestId('plugin-account-state'));
  assert.equal(screen.queryByTestId('plugin-auth-track-only'), null);
  fireEvent.click(screen.getByTestId('plugin-logout-btn'));
  await waitFor(() => assert.equal(sent.length, 1), { timeout: 2000 });
  assert.deepEqual(sent[0], { action: 'auth_logout', plugin_id: 'demo' });
  await waitFor(() => assert.equal(globalThis.__pluginAuthTest.cleared.length, 1));
  view.unmount();

  globalThis.__pluginAuthTest.detail = { data: { data: detail([track('only', '账号登录', 'signed_out')]) }, isLoading: false, refetch: async () => {} };
  render(React.createElement(PluginDetail, { pluginId: "demo", offline: false }), { wrapper });
  assert.equal(screen.queryByTestId('plugin-logout-btn'), null);
});

test('登录弹窗副标题写账号序号，外部校验展示真实三段操作步骤', async () => {
  globalThis.__pluginAuthTest.sendOp = async () => ({
    phase: 'done', data: { session_id: 's', kind: 'external_verify', status: 'pending', verify_url: 'https://example.com/verify', interval_ms: 60_000 },
  });
  const view = render(React.createElement(PluginAuthDialog, {
    open: true, pluginId: 'demo', pluginName: '示例插件',
    steps: [{ trackId: 'feishu', label: '飞书账号' }, { trackId: 'sso', label: '公司 SSO' }],
    authSteps: ['qr', 'scanned', 'external_verify'], onClose: () => {}, onSuccess: () => {},
  }), { wrapper });
  await screen.findByTestId('auth-external-verify-step');
  assert.equal(screen.getByTestId('auth-subtitle').textContent, '账号 1/2 · 飞书账号');
  assert.equal(screen.queryByText(/共 2 步/), null);
  const steps = within(screen.getByTestId('auth-operation-steps')).getAllByText(/手机扫码|外部授权|登录成功/);
  assert.deepEqual(steps.map((el) => el.textContent), ['手机扫码', '外部授权', '登录成功']);
  assert.equal(steps[0].parentElement.classList.contains('done'), true);
  assert.equal(steps[1].parentElement.classList.contains('active'), true);
  view.unmount();
});

test('指定第二轨深链也显示全轨序号，但登录队列只有目标轨', async () => {
  const sent = [];
  globalThis.__pluginAuthTest.detail = {
    data: { data: detail([track('feishu', '飞书账号', 'signed_in', { account: '飞书示例' }), track('sso', '公司 SSO', 'signed_out')]) },
    isLoading: false, refetch: async () => {},
  };
  globalThis.__pluginAuthTest.sendOp = async (op) => {
    sent.push(op.payload);
    return { phase: 'done', data: { session_id: 's', kind: 'qr', status: 'pending' } };
  };
  const view = render(React.createElement(PluginDetail, {
    pluginId: 'demo', offline: false, autoOpenAuth: true, autoAuthTrack: 'sso',
  }), { wrapper });
  await waitFor(() => assert.equal(screen.getByTestId('auth-subtitle').textContent, '账号 2/2 · 公司 SSO'));
  assert.deepEqual(sent.filter((p) => p.action === 'auth_start'), [{ action: 'auth_start', plugin_id: 'demo', track_id: 'sso' }]);
  view.unmount();
});

test('设备授权等待时只显示当前设备授权，不虚构已完成的手机扫码', async () => {
  globalThis.__pluginAuthTest.sendOp = async () => ({
    phase: 'done', data: { session_id: 'd', kind: 'device_code', status: 'pending', qr: { size: 3, rows: ['110', '010', '101'] }, device_code: { verify_url: 'https://example.com/device' } },
  });
  const view = render(React.createElement(PluginAuthDialog, {
    open: true, pluginId: 'demo', pluginName: '示例插件', steps: [{ trackId: 'device', label: '设备授权' }],
    authSteps: ['device_code'], onClose: () => {}, onSuccess: () => {},
  }), { wrapper });
  await screen.findByTestId('auth-device-step');
  const steps = within(screen.getByTestId('auth-operation-steps')).getAllByText(/设备授权|登录成功/);
  assert.deepEqual(steps.map((el) => el.textContent), ['设备授权', '登录成功']);
  assert.equal(steps[0].parentElement.classList.contains('active'), true);
  assert.equal(steps[1].parentElement.classList.contains('pending'), true);
  assert.equal(screen.queryByText('手机扫码'), null);
  view.unmount();
});

test('数字验证码也走同一条通用步骤条，不把一条账号写成两步', async () => {
  globalThis.__pluginAuthTest.sendOp = async () => ({ phase: 'done', data: { session_id: 'p', kind: 'fields', mode: 'pin', status: 'need_verifycode' } });
  const view = render(React.createElement(PluginAuthDialog, {
    open: true, pluginId: 'demo', pluginName: '示例插件', steps: [{ trackId: 'pin', label: '数字验证码' }],
    authSteps: ['qr', 'pin'], onClose: () => {}, onSuccess: () => {},
  }), { wrapper });
  await screen.findByTestId('auth-pin-step');
  assert.equal(screen.getByTestId('auth-subtitle').textContent, '数字验证码');
  const steps = within(screen.getByTestId('auth-operation-steps')).getAllByText(/手机扫码|验证码|登录成功/);
  assert.deepEqual(steps.map((el) => el.textContent), ['手机扫码', '验证码', '登录成功']);
  assert.equal(steps[0].parentElement.classList.contains('done'), true);
  assert.equal(steps[1].parentElement.classList.contains('active'), true);
  view.unmount();
});
