// 设置页方案 A（单层分组左栏 + 3 大组目录 + 扩展与通用搜索 + 自定义时间格式校验）单测
// 跑：node --import ./scripts/alias.mjs --test scripts/settings-nav.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as N from '../client/src/cv/settingsNav.ts';
import * as S from '../client/src/cv/settingsSearch.ts';
const { validateTimeInput } = N;

test('composeSettingsTabs 与 groupSettingsTabs：3 大组顺序固定，“能做什么”在有更新页时并入更新页，无更新页时退回“关于”', () => {
  const base = [
    { key: 'config', label: '模型' },
    { key: 'workspace', label: '工作空间' },
    { key: 'memory', label: '记忆' },
    { key: 'proxy', label: '代答' },
  ];
  const withUp = N.composeSettingsTabs({
    baseTabs: base,
    quotaTab: { key: 'quota', label: '账号额度' },
    upgradeTab: { key: 'upgrade', label: '更新' },
    aboutTab: { key: 'about', label: '关于' },
  });
  assert.deepEqual(withUp.map((t) => t.key), ['general', 'config', 'workspace', 'memory', 'proxy', 'usage', 'quota', 'upgrade']);
  const groups = N.groupSettingsTabs(withUp);
  assert.deepEqual(groups.map((g) => [g.label, g.tabs.map((t) => t.label)]), [
    ['常规与偏好', ['通用', '模型', '代答']],
    ['环境与记忆', ['工作空间', '记忆']],
    ['运行与系统', ['用量', '账号额度', '更新']],
  ]);
  for (const g of groups) {
    for (const t of g.tabs) {
      assert.ok(Array.from(t.label).length >= 2 && Array.from(t.label).length <= 4, `菜单名长度应在 2–4 字：${t.label}`);
    }
  }
  assert.equal(N.aboutTargetPath(true), '/settings/upgrade?at=about');
  assert.equal(N.aboutTargetPath(false), '/settings/about');

  const noUp = N.composeSettingsTabs({
    baseTabs: base,
    quotaTab: null,
    upgradeTab: null,
    aboutTab: { key: 'about', label: '关于' },
  });
  assert.ok(noUp.some((t) => t.key === 'about'));
  assert.equal(N.tabGroupOf('general'), 'prefs');
  assert.equal(N.tabGroupOf('workspace'), 'work');
  assert.equal(N.tabGroupOf('quota'), 'system');
});

test('设置搜索覆盖通用、扩展（任意会话 /agent）、记住的工作区以及并入更新页的关于与能力', () => {
  const row = (key, label, text, when = '') => ({ key, kind: `k_${key}`, label, current: text, text, options: [], editable: true, ...(when ? { when } : {}) });
  const tabs = [
    { key: 'general', label: '通用' },
    { key: 'config', label: '模型' },
    { key: 'proxy', label: '代答' },
    { key: 'workspace', label: '工作空间' },
    { key: 'memory', label: '记忆' },
    { key: 'usage', label: '用量' },
    { key: 'quota', label: '账号额度' },
    { key: 'upgrade', label: '更新' },
  ];
  const data = {
    tabs: [],
    feishu: '',
    config: {
      summary: '',
      locked: '',
      more_note: '',
      topic: {
        title: '新话题',
        rows: [row('t_model', '模型', 'Opus'), row('reply_doc', '长回答', '直接发卡片')],
        trusted: [{ key: 'ws1', text: '/work/demo' }],
      },
      reminders: [row('digest_times', '早晚汇总', '09:30,23:30'), row('quiet_hours', '夜间免打扰', '跟随早晚汇总')],
      auto_upgrade: row('auto_upgrade', '定时自动升级', '05:00'),
      extensions: [
        {
          key: 'agent_anywhere',
          tab: 'proxy',
          title: '任意会话的 /agent',
          note: '在任意飞书会话里触发',
          rows: [{ id: 'prefix', label: '触发词', kind: 'text', value: '/agent' }],
          model_rows: [row('e_model', '模型', 'Gemini')],
        },
      ],
      more: [],
    },
    proxy: { summary: '', enabled: true, group: '', login_ok: true, problems: [], rows: [row('p_model', '模型', 'Gemini')], contacts: [] },
    repos: { home: { tail: 'work' }, items: [], worktrees: { total: 0, prunable: [] } },
    about: { host: 'dev', harnesses: ['Antigravity'], down: [], groups: [], features: [{ name: '看板', group: '', good: '', on: true, line: '', switch: '' }], extensions: ['covey_internal'], state_dir: '' },
  };
  const groups = S.searchGroups(data, tabs);
  assert.ok(S.filterGroups(groups, '外观').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '话题排序').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '早晚汇总').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '定时自动升级').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '长回答').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '/agent').some((g) => g.tab === 'proxy' && g.look === 'ext'));
  assert.ok(S.filterGroups(groups, '已授权目录').some((g) => g.tab === 'workspace'));
  const aboutHit = S.filterGroups(groups, '能做什么').find((g) => g.id === 'about:all');
  assert.ok(aboutHit);
  assert.equal(aboutHit.tab, 'upgrade');
  assert.equal(aboutHit.items[0].to, '/settings/upgrade?at=about');
});

test('自定义时间输入前端预检与后端契约对齐（早晚汇总、夜间免打扰、定时自动升级）', () => {
  assert.equal(validateTimeInput('digest_times', '09:30,21:30'), '');
  assert.equal(validateTimeInput('digest_times', '9:30，21:30'), '');
  assert.equal(validateTimeInput('digest_times', 'off'), '');
  assert.notEqual(validateTimeInput('digest_times', ''), '');
  assert.notEqual(validateTimeInput('digest_times', '09:30 21:30'), '');
  assert.notEqual(validateTimeInput('digest_times', '08:00,09:00,10:00,11:00,12:00,13:00,14:00'), '');
  assert.notEqual(validateTimeInput('digest_times', '25:00'), '');
  assert.equal(validateTimeInput('quiet_hours', '23:00-08:30'), '');
  assert.equal(validateTimeInput('quiet_hours', '23:00～8:30'), '');
  assert.equal(validateTimeInput('quiet_hours', ''), '');
  assert.notEqual(validateTimeInput('quiet_hours', '22:00-22:00'), '');
  assert.notEqual(validateTimeInput('quiet_hours', '23点到8点'), '');
  assert.equal(validateTimeInput('auto_upgrade', '05:00'), '');
  assert.equal(validateTimeInput('auto_upgrade', '5:00'), '');
  assert.equal(validateTimeInput('auto_upgrade', ''), '');
  assert.notEqual(validateTimeInput('auto_upgrade', '05:99'), '');
});

test('静态能力位驱动左栏：冷启 loading 期与异步接口加载后菜单结构完全不变，不插队、不改名', () => {
  const settingsData = {
    ops: ['memory_edit', 'quota_refresh', 'upgrade', 'schedule_save'],
    about: {
      host: 'dev', harnesses: [], down: [], groups: [], extensions: [], state_dir: '',
      features: [{ name: '记忆', group: '', good: '', on: true, line: '', switch: '' }],
    },
  };
  const loadingFlags = N.resolveStaticNavFlags(settingsData, 'loading');
  const loadedFlags = N.resolveStaticNavFlags(settingsData, 'v43');
  assert.deepEqual(loadingFlags, { memory: true, quota: true, upgrade: true, schedules: true });
  assert.deepEqual(loadedFlags, loadingFlags);

  // about 明确关闭记忆或异步返回 off 时不显示记忆项
  const memOffData = { ...settingsData, about: { ...settingsData.about, features: [{ name: '记忆', group: '', good: '', on: false, line: '', switch: '' }] } };
  assert.equal(N.resolveStaticNavFlags(memOffData, 'loading').memory, false);
  assert.equal(N.resolveStaticNavFlags(settingsData, 'off').memory, false);

  // 无升级与额度能力位时，直接落到“关于”而不先画后删
  const bareFlags = N.resolveStaticNavFlags({ ops: ['settings'], about: null }, 'loading');
  assert.deepEqual(bareFlags, { memory: false, quota: false, upgrade: false, schedules: false });
});
